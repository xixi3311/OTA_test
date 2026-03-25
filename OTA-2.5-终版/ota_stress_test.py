"""
OTA 自动化压测主脚本 v3.4
所有配置项在 config.py 中修改，不需要动本文件

v3.4 改动：
  1. enter_live：resource-id=rootLayout 点击设备卡片
  2. wait_and_click_upgrade_popup：resource-id=tvTitle+tvRight，先确认弹窗再点击
  3. wait_ota_page_and_start：resource-id=btnUpgradeImmediately
  4. 多条记录取 addTime 最大的，避免拿到历史旧记录
  5. OTA未成功时跳过卡刷，直接进入下一轮
  6. 卡刷后只等设备上线，不验证固件版本（设备不上报版本）

依赖安装：
    pip install requests pyserial uiautomator2 pandas openpyxl
"""

import time
import serial
import subprocess
import requests
import pandas as pd
from datetime import datetime
import uiautomator2 as u2
import config

# ── API 请求头 ──────────────────────────────────────────────
API_HEADERS = {
    "Accept":       "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Cookie":       config.COOKIE,
    "X-Token":      config.X_TOKEN,
    "X-User-Id":    config.X_USER_ID,
    "Host":         "lop.herospeed.net",
    "Referer":      "https://lop.herospeed.net/",
    "User-Agent":   "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/145.0.0.0",
}
BASE_URL = "https://lop.herospeed.net/api/otaUpgrade"

# ── 状态码字典（来源：平台字典接口）────────────────────────
STATUS_MAP = {0:"未开始", 1:"成功", 2:"已开始", 3:"失败", 4:"作废", 5:"草稿"}
STEP_MAP   = {
    -1:"一般错误-设备sdk",      -2:"取固件失败-设备sdk",
    -3:"检查固件失败-设备sdk",  -4:"写固件失败-设备sdk",
    -5:"下载固件任务已存在",    -6:"获取固件下载url失败",
    -7:"OTA低电量",             -8:"OTA低电量开始升级",
    -9:"OTA低电量资源不足",     -100:"设备长期离线-服务端标记",
    -101:"升级超时-服务端标记", -102:"同版本升级-服务端标记",
}

import os

# ── 日志和结果文件路径 ───────────────────────────────────────
_start_time = datetime.now()
_script_dir = os.path.dirname(os.path.abspath(__file__))
_result_dir = os.path.join(_script_dir, "OTA_result")
_log_dir    = os.path.join(_script_dir, "OTA_log")
os.makedirs(_result_dir, exist_ok=True)
os.makedirs(_log_dir,    exist_ok=True)

_time_str    = _start_time.strftime("%Y-%m-%d_%H-%M-%S")
OUTPUT_FILE  = os.path.join(_result_dir, f"ota_stress_{_time_str}.xlsx")
LOG_FILE     = os.path.join(_log_dir,    f"ota_stress_{_time_str}.log")
LOGCAT_FILE  = os.path.join(_log_dir,    f"phone_logcat_{_time_str}.log")

_logcat_proc = None  # adb logcat 子进程
last_push_at = 0.0  # 上一次成功推送卡刷包的时间戳

def keepalive_phone(d):
    """
    手机App保活：下拉刷新首页，防止长时间等待时App退后台或屏幕休眠
    只在首页有效，其他页面调用无副作用
    """
    try:
        subprocess.run(
            ["adb", "-s", config.ADB_DEVICE_SERIAL, "shell",
             "input keyevent KEYCODE_MENU"],
            timeout=5, capture_output=True
        )
        # 下拉刷新首页
        d.swipe(540, 400, 540, 800, duration=0.5)
        log(f"  [App] 📱 保活：下拉刷新首页")
    except Exception:
        pass


def start_logcat():
    """启动手机日志抓取（后台运行）"""
    global _logcat_proc
    try:
        f = open(LOGCAT_FILE, "w", encoding="utf-8", errors="replace")
        _logcat_proc = subprocess.Popen(
            ["adb", "-s", config.ADB_DEVICE_SERIAL, "logcat", "-v", "time"],
            stdout=f, stderr=subprocess.DEVNULL
        )
        log(f"  [App] 手机日志已开始记录 → {os.path.basename(LOGCAT_FILE)}")
    except Exception as e:
        log(f"  [App] ⚠️  手机日志启动失败: {e}")

def stop_logcat():
    """停止手机日志抓取"""
    global _logcat_proc
    if _logcat_proc:
        try:
            _logcat_proc.terminate()
            _logcat_proc.wait(timeout=5)
        except Exception:
            pass
        _logcat_proc = None
        log(f"  [App] 手机日志已停止 → {os.path.basename(LOGCAT_FILE)}")

def log(msg: str, end="\n"):
    """带时间戳的日志，同时输出到控制台和日志文件"""
    ts   = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, end=end, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + (end if end != "\r" else "\n"))


# ============================================================
# 模块：继电器
# ============================================================

class Relay:
    CMD_ON  = bytes([0xA0, 0x01, 0x01, 0xA2])  # 1路开 = 上电
    CMD_OFF = bytes([0xA0, 0x01, 0x00, 0xA1])  # 1路关 = 断电

    def __init__(self):
        self.ser = serial.Serial(config.RELAY_PORT, config.RELAY_BAUDRATE, timeout=1)
        time.sleep(0.5)
        log(f"  [继电器] 已连接 {config.RELAY_PORT}")

    def power_off(self):
        self.ser.write(self.CMD_OFF)   # 1路关 = 断电
        log(f"  [继电器] ⚡ 断电")

    def power_on(self):
        self.ser.write(self.CMD_ON)    # 1路开 = 上电
        log(f"  [继电器] ⚡ 上电")

    def close(self):
        self.ser.close()


# ============================================================
# 模块：平台 API
# ============================================================

def get_latest_record(records: list) -> dict:
    """
    同一设备可能有多条 OTA 记录（历史轮次 + 当前轮次）
    取 addTime 最大的那条作为当前记录
    """
    matched = [r for r in records if r.get("deviceId") == config.DEVICE_ID]
    if not matched:
        return None
    return max(matched, key=lambda r: r.get("addTime", 0))


def push_flash_files() -> bool:
    """
    通过 adb push 把卡刷文件推送到摄像头 SD 卡
    使用 CAMERA_ADB_SERIAL 指定摄像头设备，避免和手机冲突
    """
    global last_push_at
    log(f"  [ADB] 推送卡刷文件到摄像头 /mnt/sdcard/...")
    now = time.time()
    cooldown = getattr(config, "PUSH_COOLDOWN", 0)
    if last_push_at and cooldown > 0 and now - last_push_at < cooldown:
        wait_sec = cooldown - (now - last_push_at)
        log(f"  [ADB] 距离上一次推包仅 {int(now - last_push_at)}s，等待 {int(wait_sec)}s 再推送")
        time.sleep(wait_sec)
    files = {
        config.FLASH_SIGNATURE: "/mnt/sdcard/signature.bin",
        config.FLASH_PLINKOTA:  "/mnt/sdcard/plinkota.bin",
    }
    for local, remote in files.items():
        result = subprocess.run(
            ["adb", "-s", config.CAMERA_ADB_SERIAL, "push", local, remote],
            capture_output=True, text=True, timeout=60
        )
        if result.returncode != 0:
            log(f"  [ADB] ❌ 推送失败: {local}\n{result.stderr}")
            return False
        log(f"  [ADB] ✅ {local} → {remote}")
    # 等待文件写入完全完成，再发重启命令
    log(f"  [ADB] 等待文件写入稳定({config.PUSH_WAIT}s)...")
    time.sleep(config.PUSH_WAIT)
    last_push_at = time.time()
    return True


def reboot_camera() -> bool:
    """
    通过 adb reboot 重启摄像头，触发 SD 卡卡刷
    比继电器断电更简洁，接USB充电时也能正常使用
    """
    log(f"  [ADB] 发送重启命令到摄像头...")
    result = subprocess.run(
        ["adb", "-s", config.CAMERA_ADB_SERIAL, "reboot"],
        capture_output=True, text=True, timeout=15
    )
    if result.returncode != 0:
        log(f"  [ADB] ❌ 重启失败: {result.stderr}")
        return False
    log(f"  [ADB] ✅ 重启命令已发送，等待摄像头重启并卡刷...")
    return True


def api_add_validate_device() -> tuple:
    """
    POST addValidateDevice
    返回 (success: bool, is_new_record: bool)
    - code=0：成功，创建了新记录
    - code=5009：已存在可升级记录，复用旧记录
    - 其他：失败
    """
    url  = f"{BASE_URL}/addValidateDevice"
    body = {"ouId": config.OU_ID, "deviceIds": [config.DEVICE_ID]}
    resp = requests.post(url, json=body, headers=API_HEADERS, timeout=15)
    data = resp.json()
    code = data.get("code")
    msg  = data.get("msg", "")
    if code == 0:
        log(f"  [平台] ✅ 添加验证设备成功（新记录）")
        return True, True
    if code == 5009 or "已存在" in msg or "重复" in msg or "duplicate" in msg.lower():
        log(f"  [平台] ℹ️  {msg}，复用已有记录")
        return True, False
    log(f"  [平台] ❌ 添加失败: {msg} {data.get('detail', '')}")
    return False, False


def dingtalk_notify(title: str, content: str):
    """发送钉钉机器人通知，未配置则静默跳过"""
    if not config.DINGTALK_WEBHOOK or not config.DINGTALK_SECRET:
        return
    try:
        import hmac, hashlib, base64, urllib.parse
        ts  = str(round(time.time() * 1000))
        msg = f"{ts}\n{config.DINGTALK_SECRET}"
        sig = base64.b64encode(
            hmac.new(config.DINGTALK_SECRET.encode(), msg.encode(), hashlib.sha256).digest()
        ).decode()
        url = f"{config.DINGTALK_WEBHOOK}&timestamp={ts}&sign={urllib.parse.quote_plus(sig)}"
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": f"### {title}\n{content}"}
        }
        resp = requests.post(url, json=payload, timeout=10)
        if resp.json().get("errcode") != 0:
            log(f"  [钉钉] 发送失败: {resp.text}")
    except Exception as e:
        log(f"  [钉钉] 通知异常: {e}")


_token_expires_at = 0  # Token过期时间戳（毫秒）

def auto_login() -> bool:
    """自动登录平台获取Token，更新 API_HEADERS"""
    global _token_expires_at
    url  = "https://lop.herospeed.net/api/base/login"
    body = {"username": config.LOGIN_USERNAME, "password": config.LOGIN_PASSWORD}
    headers = {"Content-Type": "application/json", "Cookie": config.COOKIE}
    try:
        resp = requests.post(url, json=body, headers=headers, timeout=15)
        data = resp.json()
        if data.get("code") == 0:
            token             = data["data"]["token"]
            user_id           = str(data["data"]["user"]["ID"])
            _token_expires_at = data["data"].get("expiresAt", 0)
            config.X_TOKEN    = token
            config.X_USER_ID  = user_id
            API_HEADERS["X-Token"]   = token
            API_HEADERS["X-User-Id"] = user_id
            expire_str = datetime.fromtimestamp(_token_expires_at / 1000).strftime("%Y-%m-%d %H:%M:%S") if _token_expires_at else "未知"
            log(f"  [平台] ✅ 登录成功，Token有效期至 {expire_str}")
            return True
        log(f"  [平台] ❌ 登录失败: {data.get('msg')}")
        return False
    except Exception as e:
        log(f"  [平台] ❌ 登录异常: {e}")
        return False


def check_and_refresh_token():
    """每轮开始前检查Token，剩余不足1小时自动刷新"""
    if _token_expires_at == 0:
        return
    remaining = _token_expires_at / 1000 - time.time()
    if remaining < 3600:
        log(f"  [平台] Token剩余{int(remaining/60)}分钟，自动刷新...")
        auto_login()


def get_latest_records() -> list:
    """
    获取最新的OTA记录（平台升序排列，最新记录在最后一页）
    先查第1页拿total，算出最后一页，再查最后一页
    """
    url = f"{BASE_URL}/upgradeRecord"
    try:
        resp  = requests.get(url, headers=API_HEADERS,
                             params={"ouId": config.OU_ID, "page": 1, "pageSize": 10},
                             timeout=15)
        data  = resp.json().get("data", {})
        total = data.get("total", 0)
        if total == 0:
            return []
        page_size = 100
        last_page = max(1, (total + page_size - 1) // page_size)
        resp2 = requests.get(url, headers=API_HEADERS,
                             params={"ouId": config.OU_ID, "page": last_page, "pageSize": page_size},
                             timeout=15)
        return resp2.json().get("data", {}).get("list", [])
    except Exception:
        return []


def api_get_current_oud_id() -> int:
    """查当前最新记录的 oudId"""
    try:
        records = get_latest_records()
        matched = [r for r in records if r.get("deviceId") == config.DEVICE_ID]
        if matched:
            rec = max(matched, key=lambda r: r.get("addTime", 0))
            return rec.get("oudId", 0)
    except Exception:
        pass
    return 0


def api_wait_new_oud_id(old_oud_id: int) -> tuple:
    """
    等平台创建新的OTA记录，返回 (oud_id, is_new)
    is_new=True  找到新记录，正常走阶段1等status变0/2
    is_new=False 超时降级，跳过阶段1直接等终态（旧记录已是终态，阶段1永远等不到）
    """
    log(f"  [平台] 等待平台创建本轮OTA记录（旧oudId={old_oud_id}）...")
    deadline = time.time() + config.TIMEOUT_NEW_OUD_ID
    while time.time() < deadline:
        new_id = api_get_current_oud_id()
        if new_id and new_id != old_oud_id:
            log(f"  [平台] ✅ 新记录已创建 oudId={new_id}")
            return new_id, True
        time.sleep(2)
    log(f"  [平台] ⚠️  {config.TIMEOUT_NEW_OUD_ID}s内未检测到新记录，降级使用 oudId={old_oud_id}（跳过阶段1）")
    return old_oud_id, False


def api_wait_ota_complete(oud_id: int, skip_phase1: bool = False) -> dict | None:
    """
    轮询指定 oudId 的记录，等待 OTA 完成：
    阶段1：等记录进入进行中（status=0或2）
           skip_phase1=True 时跳过（降级用旧oudId时，旧记录已是终态，阶段1永远等不到）
    阶段2：等记录变为终态（status 非0非2），最多等 TIMEOUT_OTA_COMPLETE
    超过30分钟硬上限则放弃，返回 None（不断电）
    每4分钟下拉刷新首页保活，防止手机休眠
    """
    TIMEOUT_HARD   = config.TIMEOUT_OTA_HARD
    TIMEOUT_ACTIVE = config.TIMEOUT_OTA_COMPLETE
    log(f"  [平台] 轮询OTA结果 oudId={oud_id}...")
    start_time     = time.time()
    warn_count     = 0
    activated      = skip_phase1
    last_keepalive = time.time()

    while True:
        try:
            records = get_latest_records()
            matched = [r for r in records if r.get("oudId") == oud_id]
            if matched:
                rec     = matched[0]
                status  = rec.get("completeStatus")
                step    = rec.get("upgradeStep")
                elapsed = int(time.time() - start_time)

                if not activated:
                    log(f"  [平台] 等待OTA开始 status={status}({STATUS_MAP.get(status,'?')}) 已等{elapsed}s    ", end="\r")
                    if status in (0, 2):
                        activated = True
                        log(f"  [平台] OTA已开始 status={status}，开始等结果...")
                    elif elapsed > TIMEOUT_ACTIVE:
                        log(f"  [平台] ⚠️  等待OTA开始已超{elapsed}s，继续等...")
                else:
                    log(f"  [平台] status={status}({STATUS_MAP.get(status,'?')}) "
                        f"step={step} 已等{elapsed}s    ", end="\r")
                    if status not in (0, 2):
                        log(f"  [平台] status={status}({STATUS_MAP.get(status,'?')}) "
                            f"step={step} 已等{elapsed}s    ")
                        return rec
        except Exception as e:
            log(f"  [平台] 请求异常: {e}")

        elapsed = time.time() - start_time
        if elapsed >= TIMEOUT_HARD:
            log(f"  [平台] ❌ OTA等待超过{TIMEOUT_HARD//60}分钟，放弃本轮（不断电）")
            return None
        if activated and elapsed > config.TIMEOUT_OTA_COMPLETE:
            new_warn = int((elapsed - config.TIMEOUT_OTA_COMPLETE) // 60)
            if new_warn > warn_count:
                warn_count = new_warn
                log(f"  [平台] ⚠️  OTA已超过{int(elapsed)}s，继续等待（绝不断电）...")

        # 每4分钟下拉刷新首页保活
        if time.time() - last_keepalive >= 240:
            try:
                subprocess.run(
                    ["adb", "-s", config.ADB_DEVICE_SERIAL, "shell",
                     "input swipe 540 400 540 800 500"],
                    timeout=5, capture_output=True
                )
                log(f"  [App] 📱 保活：下拉刷新首页")
                last_keepalive = time.time()
            except Exception:
                pass
        time.sleep(5)


def api_wait_device_online() -> bool:
    """
    等最新记录的设备重新上线（deviceInfo.status==1）
    每4分钟通过adb下拉刷新首页保活，防止手机休眠
    """
    log(f"  [平台] 等待设备上线（卡刷完成后重新上电）...")
    deadline       = time.time() + config.TIMEOUT_DEVICE_ONLINE
    last_keepalive = time.time()
    while time.time() < deadline:
        try:
            records = get_latest_records()
            rec = get_latest_record(records)
            if rec:
                online = rec.get("deviceInfo", {}).get("status")
                log(f"  [平台] 在线状态={online}    ", end="\r")
                if online == 1:
                    print()
                    log(f"  [平台] ✅ 设备已上线")
                    return True
        except Exception as e:
            print(f"\n  [平台] 请求异常: {e}")
        # 每4分钟下拉刷新首页保活
        if time.time() - last_keepalive >= 240:
            try:
                subprocess.run(
                    ["adb", "-s", config.ADB_DEVICE_SERIAL, "shell",
                     "input swipe 540 400 540 800 500"],
                    timeout=5, capture_output=True
                )
                log(f"  [App] 📱 保活：下拉刷新首页")
                last_keepalive = time.time()
            except Exception:
                pass
        time.sleep(5)
    print(f"\n  [平台] ❌ 等待上线超时")
    return False


def api_wait_offline_then_online() -> bool:
    """
    先等设备离线，再等重新上线（专用于异常卡刷场景）
    adb reboot后设备需要先断线再重连，直接查在线会拿到上次的状态
    """
    log(f"  [平台] 等待设备先离线...")
    deadline = time.time() + 60  # 最多等60s离线
    while time.time() < deadline:
        try:
            records = get_latest_records()
            rec = get_latest_record(records)
            if rec:
                online = rec.get("deviceInfo", {}).get("status")
                log(f"  [平台] 在线状态={online}    ", end="\r")
                if online != 1:
                    print()
                    log(f"  [平台] 设备已离线，等待重新上线...")
                    break
        except Exception:
            pass
        time.sleep(3)
    else:
        print()
        log(f"  [平台] ⚠️  60s内未检测到离线，继续等待上线...")

    # 再等上线
    return api_wait_device_online()


# ============================================================
# 模块：App 自动化
# ============================================================

class AppController:
    def __init__(self):
        log(f"  [App] 连接手机...")
        self.d = u2.connect(config.ADB_DEVICE_SERIAL)
        info   = self.d.info
        log(f"  [App] 已连接: {info.get('productName', '')} "
              f"({info.get('displayWidth')}x{info.get('displayHeight')})")

    def go_home(self):
        """重启App回到首页"""
        self.d.app_start(config.APP_PACKAGE, stop=True)
        time.sleep(3)
        log(f"  [App] 已回到首页")

    def enter_live(self) -> bool:
        """点击设备卡片进入直播页，等页面稳定后再返回"""
        log(f"  [App] 进入直播页...")
        time.sleep(2)
        card = self.d(resourceId="com.xc.sv360:id/rootLayout")
        if card.wait(timeout=15):
            card.click()
            time.sleep(config.WAIT_ENTER_LIVE)
            log(f"  [App] 已进入直播页")
            return True
        log(f"  [App] ❌ 找不到设备卡片(rootLayout)")
        return False

    def refresh_home(self):
        """首页下拉刷新设备列表"""
        # 从屏幕上方往下滑动触发下拉刷新
        self.d.swipe(540, 400, 540, 800, duration=0.5)
        time.sleep(3)
        log(f"  [App] 已下拉刷新首页")

    def wait_and_click_upgrade_popup(self) -> bool:
        """
        等待「发现新的固件版本」弹窗
        每次进直播前都先下拉刷新，最多重试3次
        """
        log(f"  [App] 等待升级弹窗（每次进直播前刷新，最多{config.TIMEOUT_POPUP_ATTEMPTS}次）...")
        for attempt in range(1, config.TIMEOUT_POPUP_ATTEMPTS + 1):
            # 每次进直播前都先下拉刷新
            log(f"  [App] 第{attempt}次：下拉刷新首页...")
            self.refresh_home()
            time.sleep(2)
            if not self.enter_live():
                return False
            log(f"  [App] 等待弹窗({config.TIMEOUT_POPUP_PER_ATTEMPT}s)...")
            deadline = time.time() + config.TIMEOUT_POPUP_PER_ATTEMPT
            while time.time() < deadline:
                if self.d(resourceId="com.xc.sv360:id/tvTitle",
                          text="发现新的固件版本").exists:
                    btn = self.d(resourceId="com.xc.sv360:id/tvRight", text="升级")
                    if btn.exists:
                        btn.click()
                        log(f"  [App] ✅ 已点击「升级」")
                        time.sleep(2)
                        return True
                self.d.screen_on()
                time.sleep(1)
            # 没出现弹窗，退回首页重试
            if attempt < 3:
                log(f"  [App] 弹窗未出现，退回首页...")
                self.back_to_home()
                time.sleep(2)
        log(f"  [App] ❌ 升级弹窗3次尝试均未出现")
        return False

    def wait_ota_page_and_start(self) -> str:
        """
        等待固件升级页，点击「立即升级」
        处理两种异常：
          1. 点击后按钮重新出现（升级失败弹窗一闪而过）→ 原地重试
          2. 点击后一直卡在「加载中」超过15秒 → 退回首页重新走流程，最多2次
        返回值：
          "ok"          — OTA已开始下载
          "low_battery" — 电量不足
          "timeout"     — 固件升级页未出现 或 多次重试均失败
        """
        for round_try in range(1, 3):
            if round_try > 1:
                log(f"  [App] 退回首页重新进入直播（第{round_try}次尝试）...")
                self.back_to_home()
                time.sleep(2)
                self.refresh_home()
                time.sleep(2)
                if not self.enter_live():
                    return "timeout"
                if not self._click_upgrade_popup():
                    return "timeout"

            log(f"  [App] 等待固件升级页（最多{config.TIMEOUT_OTA_PAGE}s）...")
            deadline = time.time() + config.TIMEOUT_OTA_PAGE
            loading_timeout = False
            while time.time() < deadline:
                try:
                    if self.d(textContains="电量不足").exists or \
                       self.d(textContains="不满足升级条件").exists:
                        log(f"  [App] ❌ 电量不足，无法升级")
                        self.click_zhidaole_if_exists()
                        return "low_battery"
                    btn = self.d(resourceId="com.xc.sv360:id/btnUpgradeImmediately",
                                 text="立即升级")
                    if not btn.exists:
                        time.sleep(2)
                        continue
                    for retry in range(1, 4):
                        try:
                            btn.click()
                        except Exception:
                            pass
                        log(f"  [App] ✅ 已点击「立即升级」（第{retry}次），等待响应...")
                        time.sleep(3)  # 先等3秒，让页面有时间响应
                        load_deadline = time.time() + 15
                        while time.time() < load_deadline:
                            time.sleep(1)
                            try:
                                btn_exists = self.d(
                                    resourceId="com.xc.sv360:id/btnUpgradeImmediately",
                                    text="立即升级").exists
                                loading = self.d(
                                    resourceId="com.xc.sv360:id/tvTitle",
                                    text="加载中").exists
                            except Exception:
                                btn_exists = False
                                loading = False
                            if btn_exists:
                                log(f"  [App] ⚠️  升级失败（按钮重新出现），第{retry}次重试...")
                                time.sleep(2)
                                btn = self.d(
                                    resourceId="com.xc.sv360:id/btnUpgradeImmediately",
                                    text="立即升级")
                                break
                            if not btn_exists and not loading:
                                log(f"  [App] ✅ OTA开始下载")
                                return "ok"
                        else:
                            log(f"  [App] ⚠️  加载中超时，退回首页重新尝试...")
                            for _ in range(3):
                                self.d.press("back")
                                time.sleep(1)
                            loading_timeout = True
                            break
                        if loading_timeout:
                            break
                    if loading_timeout:
                        break
                    log(f"  [App] ❌ 点击立即升级多次均失败")
                    return "timeout"
                except Exception as e:
                    log(f"  [App] ⚠️  固件升级页操作异常: {e}，继续等待...")
                    time.sleep(2)
        log(f"  [App] ❌ 固件升级页多次尝试均失败")
        return "timeout"

    def _click_upgrade_popup(self) -> bool:
        """内部方法：等升级弹窗并点击（供加载中重试流程使用）"""
        deadline = time.time() + config.TIMEOUT_POPUP_PER_ATTEMPT * 2
        while time.time() < deadline:
            if self.d(resourceId="com.xc.sv360:id/tvTitle",
                      text="发现新的固件版本").exists:
                btn = self.d(resourceId="com.xc.sv360:id/tvRight", text="升级")
                if btn.exists:
                    btn.click()
                    log(f"  [App] ✅ 已点击「升级」")
                    time.sleep(2)
                    return True
            time.sleep(1)
        log(f"  [App] ❌ 升级弹窗未出现")
        return False

    def click_zhidaole_if_exists(self):
        """点击「知道了」（出现在失败页或提示页）"""
        if self.d(text="知道了").exists:
            self.d(text="知道了").click()
            log(f"  [App] 已点击「知道了」")
            time.sleep(1)

    def back_to_home(self):
        """返回首页，检测到首页就停，避免多按退出App"""
        for _ in range(8):
            # 检测首页特征元素（设备列表标题）
            if self.d(resourceId="com.xc.sv360:id/tvAllDevice").exists:
                log(f"  [App] 已返回首页")
                return
            self.d.press("back")
            time.sleep(1)
        log(f"  [App] 已返回首页")


# ============================================================
# 模块：结果记录
# ============================================================

class ResultLogger:
    def __init__(self):
        self.rows = []
        self.interrupted = False  # 标记是否手动中断

    def mark_interrupted(self):
        self.interrupted = True

    def add(self, round_num, ota_rec, device_online, elapsed, error="", skip_reason=""):
        status_code = ota_rec.get("completeStatus") if ota_rec else None
        step_code   = ota_rec.get("upgradeStep")    if ota_rec else None
        if isinstance(step_code, int) and step_code < 0:
            step_label = STEP_MAP.get(step_code, f"未知({step_code})")
        elif isinstance(step_code, int) and step_code >= 0:
            step_label = f"{step_code}%"
        else:
            step_label = ""

        cur_fw  = ota_rec.get("curFirmwareVersion", "") if ota_rec else ""
        new_fw  = ota_rec.get("newFirmwareVersion", "") if ota_rec else ""
        product = ""
        try:
            product = ota_rec["lopDevice"]["product"]["model"]
        except (KeyError, TypeError):
            pass
        upgrade_time = ""
        try:
            ts = ota_rec.get("upgradeTime")
            if ts:
                upgrade_time = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass

        fail_reason = ""
        if skip_reason:
            fail_reason = skip_reason
        elif error and status_code != 1:
            fail_reason = error
        elif step_label and status_code == 3:
            fail_reason = step_label

        # 判断本轮是否是手动中断导致的未完成
        is_interrupted = self.interrupted and round_num == self.rows[-1]["轮次"] + 1 if self.rows else False

        self.rows.append({
            "轮次":           round_num,
            "开始时间":       datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "设备ID":         config.DEVICE_ID,
            "所属产品":       product,
            "升级前版本":     cur_fw or config.OLD_FIRMWARE,
            "升级后版本":     new_fw or config.NEW_FIRMWARE,
            "OTA结果":        STATUS_MAP.get(status_code, f"未知({status_code})"),
            "completeStatus": status_code,
            "upgradeStep":    step_code,
            "失败原因":       fail_reason,
            "OTA完成时间":    upgrade_time,
            "卡刷后设备上线": "✅ 是" if device_online else "❌ 否",
            "本轮耗时(s)":    round(elapsed, 1),
            "异常信息":       error,
            "备注":           "手动中断" if self.interrupted and round_num == len(self.rows) + 1 else "",
        })

    def save(self):
        if not self.rows:
            return
        from openpyxl import Workbook
        from openpyxl.styles import PatternFill, Font

        df = pd.DataFrame(self.rows)

        # 手动中断的最后一轮不计入统计
        if self.interrupted and len(df) > 0:
            calc_df = df.iloc[:-1]
        else:
            calc_df = df

        total   = len(calc_df)
        success = int((calc_df["completeStatus"] == 1).sum()) if total > 0 else 0
        fail    = int((calc_df["completeStatus"] == 3).sum()) if total > 0 else 0
        other   = total - success - fail
        rate    = f"{success/total*100:.1f}%" if total > 0 else "N/A"
        avg_t   = round(calc_df["本轮耗时(s)"].mean(), 1) if total > 0 else 0
        min_t   = round(calc_df["本轮耗时(s)"].min(), 1) if total > 0 else 0
        max_t   = round(calc_df["本轮耗时(s)"].max(), 1) if total > 0 else 0
        fail_df = calc_df[calc_df["completeStatus"] == 3]
        fail_dist = fail_df["失败原因"].value_counts().to_dict() if not fail_df.empty else {}
        fail_dist_str = "、".join([f"{k}({v}次)" for k, v in fail_dist.items()]) if fail_dist else "无"

        blue_fill   = PatternFill(start_color="DDEEFF", end_color="DDEEFF", fill_type="solid")
        header_fill = PatternFill(start_color="BDD7EE", end_color="BDD7EE", fill_type="solid")
        green_fill  = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
        red_fill    = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
        yellow_fill = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
        bold        = Font(bold=True)

        SUMMARY_COLS = ["统计时间","设备ID","OTA任务ID","旧固件版本","新固件版本",
                        "计划总轮次","实际执行轮次","成功","失败","其他/跳过","成功率",
                        "平均耗时(s)","最短耗时(s)","最长耗时(s)","失败原因分布","是否完整执行"]
        DETAIL_COLS  = ["轮次","开始时间","结果","失败原因","OTA完成时间",
                        "本轮耗时(s)","卡刷后上线","异常信息"]

        summary_vals = [
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            config.DEVICE_ID, config.OU_ID,
            config.OLD_FIRMWARE, config.NEW_FIRMWARE,
            config.TOTAL_ROUNDS, total, success, fail, other,
            rate, avg_t, min_t, max_t, fail_dist_str,
            "否（手动中断）" if self.interrupted else "是",
        ]

        wb = Workbook()
        ws = wb.active
        ws.title = "OTA压测结果"

        # 第1行：汇总表头
        for ci, col in enumerate(SUMMARY_COLS, 1):
            c = ws.cell(row=1, column=ci, value=col)
            c.fill = header_fill
            c.font = bold

        # 第2行：汇总数据
        for ci, val in enumerate(summary_vals, 1):
            c = ws.cell(row=2, column=ci, value=val)
            c.fill = blue_fill
            c.font = bold

        # 第3行：空行

        # 第4行：明细表头
        for ci, col in enumerate(DETAIL_COLS, 1):
            c = ws.cell(row=4, column=ci, value=col)
            c.fill = header_fill
            c.font = bold

        # 第5行起：每轮数据
        for ri, r in enumerate(self.rows, 5):
            sc     = r.get("completeStatus")
            result = "✅ 成功" if sc == 1 else ("❌ 失败" if sc == 3 else "⚠️ 其他")
            vals   = [
                f"第{r['轮次']}轮",
                r.get("开始时间", ""),
                result,
                r.get("失败原因", ""),
                r.get("OTA完成时间", ""),
                r.get("本轮耗时(s)", ""),
                r.get("卡刷后设备上线", ""),
                r.get("异常信息", ""),
            ]
            for ci, val in enumerate(vals, 1):
                c = ws.cell(row=ri, column=ci, value=val)
                if ci == 3:
                    if result == "✅ 成功":   c.fill = green_fill
                    elif result == "❌ 失败": c.fill = red_fill
                    else:                     c.fill = yellow_fill

        # 自动列宽
        for col in ws.columns:
            max_len = max((len(str(c.value)) if c.value else 0) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 45)

        wb.save(OUTPUT_FILE)
        print(f"\n💾 已保存: {OUTPUT_FILE}  成功率: {rate} ({success}/{total})")


# ============================================================
# 主流程
# ============================================================

def run_one_round(round_num, app, logger):
    print(f"\n{'='*55}")
    print(f"🔄  第 {round_num}/{config.TOTAL_ROUNDS} 轮  [{datetime.now().strftime('%H:%M:%S')}]")
    print(f"{'='*55}")
    t_start       = time.time()
    ota_rec       = None
    device_online = False
    error         = ""
    skip_reason   = ""

    try:
        # ── Step 1: 添加验证设备 ──────────────────────────────
        log(f"\n[1/5] 添加验证设备")
        old_oud_id = api_get_current_oud_id()
        ok, is_new = api_add_validate_device()
        if not ok:
            # 版本不匹配（设备还是新版本）→ 触发卡刷，固定等10分钟
            log(f"  [平台] ⚠️  设备版本不匹配，触发卡刷回旧版本，等待10分钟...")
            dingtalk_notify(
                f"[{config.DINGTALK_TASK_NAME}] ⚠️ 第{round_num}轮 版本不匹配自动卡刷",
                f"> **原因**: 设备还是新版本，卡刷未成功\n"
                f"> **处理**: 自动触发卡刷，固定等待10分钟\n"
                f"> **设备**: {config.DEVICE_ID}"
            )
            push_flash_files()
            reboot_camera()
            log(f"  [ADB] 卡刷已触发，固定等待10分钟让设备完成卡刷...")
            for i in range(10):  # 10分钟 = 10 × 1分钟
                time.sleep(60)
                if (i + 1) % 4 == 0:  # 第4分钟、第8分钟保活
                    keepalive_phone(app.d)
            log(f"  [平台] 等待结束，继续下一轮...")
            raise RuntimeError("版本不匹配，已触发卡刷等待10分钟，跳过本轮")

        if is_new:
            oud_id, found = api_wait_new_oud_id(old_oud_id)
            skip_phase1 = not found  # 超时降级时旧记录已是终态，跳过阶段1
        else:
            oud_id = old_oud_id
            skip_phase1 = False
            log(f"  [平台] 直接使用当前记录 oudId={oud_id}")

        # ── Step 2: App 触发 OTA 升级 ─────────────────────────
        log(f"\n[2/5] App 触发 OTA 升级")
        app.go_home()
        if not app.wait_and_click_upgrade_popup():
            raise RuntimeError("升级弹窗超时未出现")
        ota_result = app.wait_ota_page_and_start()
        if ota_result == "low_battery":
            skip_reason = "电量不足（<50%），无法升级"
            app.back_to_home()
            raise RuntimeError(skip_reason)
        elif ota_result == "timeout":
            raise RuntimeError("固件升级页未出现")

        # ── Step 3: 等待 OTA 完成 ─────────────────────────────
        log(f"\n[3/5] 等待 OTA 完成（App可能卡在下载页，属正常现象）")
        ota_rec = api_wait_ota_complete(oud_id, skip_phase1=skip_phase1)
        app.click_zhidaole_if_exists()
        app.back_to_home()

        if ota_rec is None:
            raise RuntimeError("OTA等待超过30分钟，设备可能异常，跳过本轮（未断电）")

        status = ota_rec.get("completeStatus")
        step   = ota_rec.get("upgradeStep")
        reason = STEP_MAP.get(step, "") if isinstance(step, int) and step < 0 else ""
        tag    = "✅" if status == 1 else "❌"
        print(f"  {tag} OTA结果: {STATUS_MAP.get(status, status)}  {reason}")

        # OTA未成功则跳过卡刷（摄像头还是旧版本，无需回退）
        if status != 1:
            device_online = True  # 设备还在线
            raise RuntimeError(
                f"OTA未成功: {STATUS_MAP.get(status, status)} {reason}".strip()
            )

        # ── Step 4: push卡刷文件 → adb reboot触发卡刷 ───────
        log(f"\n[4/5] 推送卡刷文件并重启摄像头触发卡刷")
        if not push_flash_files():
            raise RuntimeError("卡刷文件推送失败，跳过本轮")
        if not reboot_camera():
            raise RuntimeError("摄像头重启失败，跳过本轮")
        log(f"  等待摄像头开始重启 ({config.FLASH_WAIT}s)...")
        time.sleep(config.FLASH_WAIT)

        # ── Step 5: 等待设备上线 ──────────────────────────────
        log(f"\n[5/5] 等待设备上线")
        device_online = api_wait_device_online()
        if device_online:
            log(f"  [平台] 等待10s让平台稳定收版本...")
            time.sleep(10)

    except Exception as e:
        error = str(e)
        print(f"\n  ⚠️  {e}")

    finally:
        elapsed = time.time() - t_start
        logger.add(round_num, ota_rec, device_online, elapsed, error, skip_reason)
        print(f"\n  ⏱  耗时: {elapsed:.0f}s")
        logger.save()   # 每轮保存，中途中断也不丢数据

        # 钉钉每轮通知
        sc         = ota_rec.get("completeStatus") if ota_rec else None
        result_str = "成功✅" if sc == 1 else ("失败❌" if sc == 3 else "其他⚠️")
        ota_time   = ""
        if ota_rec:
            try:
                ts = ota_rec.get("upgradeTime")
                if ts:
                    ota_time = f"\n> **OTA完成时间**: {datetime.fromtimestamp(ts).strftime('%H:%M:%S')}"
            except Exception:
                pass
        fail_str = f"\n> **失败原因**: {error or skip_reason}" if (sc != 1 and (error or skip_reason)) else ""
        online_str = "\n> **卡刷后上线**: 是✅" if device_online else ("\n> **卡刷后上线**: 否❌" if sc == 1 else "")
        dingtalk_notify(
            f"[{config.DINGTALK_TASK_NAME}] 第{round_num}/{config.TOTAL_ROUNDS}轮 [{result_str}]",
            f"> **设备**: {config.DEVICE_ID}\n"
            f"> **结果**: {result_str}\n"
            f"> **本轮耗时**: {elapsed:.0f}s"
            f"{ota_time}"
            f"{online_str}"
            f"{fail_str}"
        )


def main():
    print("=" * 55)
    print("🚀  OTA 自动化压测 v3.4")
    print("=" * 55)
    print(f"  设备ID  : {config.DEVICE_ID}")
    print(f"  总轮数  : {config.TOTAL_ROUNDS}")
    print(f"  摄像头ADB : {config.CAMERA_ADB_SERIAL}")
    print(f"  旧固件   : {config.OLD_FIRMWARE}")
    print(f"  新固件   : {config.NEW_FIRMWARE}")
    print()
    print("  运行前确认：")
    print("  1. 摄像头和手机都已连接 PC（adb devices 能看到两个设备）")
    print("  2. SD卡已插入摄像头（空卡即可，文件由脚本自动push）")
    print("  3. 手机 App 在前台")
    print()
    input("  确认无误，按回车开始...")

    # 自动登录获取Token
    print()
    log("  [平台] 正在自动登录...")
    if not auto_login():
        print("  ❌ 登录失败，请检查账号密码后重试")
        return

    # 启动通知
    dingtalk_notify(
        f"[{config.DINGTALK_TASK_NAME}] OTA压测已启动",
        f"> **设备ID**: {config.DEVICE_ID}\n"
        f"> **固件**: {config.OLD_FIRMWARE} → {config.NEW_FIRMWARE}\n"
        f"> **计划轮次**: {config.TOTAL_ROUNDS}\n"
        f"> **OTA任务ID**: {config.OU_ID}\n"
        f"> **开始时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    )

    start_logcat()  # 开始抓手机日志
    app    = AppController()
    logger = ResultLogger()
    consecutive_fails = 0
    MAX_CONSECUTIVE   = 3

    try:
        for i in range(1, config.TOTAL_ROUNDS + 1):
            check_and_refresh_token()  # 每轮检查Token
            run_one_round(i, app, logger)

            # 版本不匹配时已在run_one_round里触发卡刷等待，主循环无需额外处理
            consecutive_fails = 0
    except KeyboardInterrupt:
        print("\n\n⚠️  手动中断")
        logger.mark_interrupted()
    finally:
        stop_logcat()   # 停止手机日志
        logger.save()
        print("\n✅  压测结束")
        # 钉钉汇总通知
        rows = logger.rows
        calc = rows[:-1] if logger.interrupted and rows else rows
        total   = len(calc)
        success = sum(1 for r in calc if r.get("completeStatus") == 1)
        rate    = f"{success/total*100:.1f}%" if total > 0 else "N/A"
        dingtalk_notify(
            f"[{config.DINGTALK_TASK_NAME}] 压测完成{'（手动中断）' if logger.interrupted else ''}",
            f"> **设备**: {config.DEVICE_ID}\n"
            f"> **固件**: {config.OLD_FIRMWARE} → {config.NEW_FIRMWARE}\n"
            f"> **执行轮次**: {total}/{config.TOTAL_ROUNDS}\n"
            f"> **成功率**: {rate} ({success}/{total})\n"
            f"> **报告**: {OUTPUT_FILE}"
        )


if __name__ == "__main__":
    main()
