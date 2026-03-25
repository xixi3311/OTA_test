# OTA 自动化压测技术方案 v3.4

---

## 一、项目概述

对摄像头固件 OTA 升级进行自动化压测，实现无人值守循环测试：

```
设备处于旧固件
    ↓
平台下发OTA → App触发升级 → 设备升级到新固件
    ↓
adb push 卡刷文件 → adb reboot → 设备回退到旧固件
    ↓
循环 N 轮
```

---

## 二、文件结构

```
OTA自动化/
├── ota_stress_test.py         # 主脚本（不需要改）
├── config.py                  # 配置文件（只改这个）
├── flash_now.py               # 手动触发卡刷工具（独立使用）
├── OTA_result/                # Excel 报告输出目录
└── OTA_log/
    ├── ota_stress_时间戳.log          # 脚本运行日志（带时间戳）
    └── phone_logcat_时间戳.log        # 手机 adb logcat 完整日志
```

---

## 三、配置文件说明（config.py）

### 第一部分：常改参数（每次换设备/版本/任务时改这里）

| 参数 | 说明 | 何时改 |
|------|------|--------|
| `TOTAL_ROUNDS` | 压测总轮数 | 每次压测前 |
| `DEVICE_ID` | 摄像头设备ID | 换设备时 |
| `OU_ID` | 平台OTA任务ID（URL里的ouId） | 换固件版本时 |
| `OLD_FIRMWARE` | 卡刷回退目标版本号 | 换固件版本时 |
| `NEW_FIRMWARE` | OTA升级目标版本号 | 换固件版本时 |
| `ADB_DEVICE_SERIAL` | 手机序列号（adb devices查看） | 换手机时 |
| `CAMERA_ADB_SERIAL` | 摄像头序列号（adb devices查看） | 换摄像头时 |
| `FLASH_SIGNATURE` | 本地 signature.bin 路径 | 换电脑/路径时 |
| `FLASH_PLINKOTA` | 本地 plinkota.bin 路径 | 换电脑/路径时 |
| `LOGIN_USERNAME` | 平台账号 | 换账号时 |
| `LOGIN_PASSWORD` | 平台加密密码（F12抓包获取，固定不变） | 换账号时 |
| `DINGTALK_WEBHOOK` | 钉钉机器人Webhook URL | 首次配置 |
| `DINGTALK_SECRET` | 钉钉加签密钥（SEC开头） | 首次配置 |
| `DINGTALK_TASK_NAME` | 任务名（区分多个压测任务） | 按需修改 |

> **LOGIN_PASSWORD 获取方式**：浏览器登录平台 → F12 → Network → 找 login 请求 → 负载(Payload) → 复制 password 字段（U2FsdGVk 开头的字符串）

### 第二部分：系统参数（一般不改）

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `TIMEOUT_OTA_COMPLETE` | 540s | OTA正常超时，超过后每分钟打警告继续等 |
| `TIMEOUT_OTA_HARD` | 1800s | OTA硬上限（30分钟），超时放弃本轮不断电 |
| `TIMEOUT_DEVICE_ONLINE` | 480s | 等设备卡刷后重新上线超时 |
| `TIMEOUT_NEW_OUD_ID` | 15s | 等平台建新OTA记录超时 |
| `TIMEOUT_POPUP_PER_ATTEMPT` | 15s | 每次进直播等升级弹窗时间 |
| `TIMEOUT_POPUP_ATTEMPTS` | 5次 | 升级弹窗最多重试次数 |
| `WAIT_ENTER_LIVE` | 5s | 进直播后等页面稳定时间 |
| `TIMEOUT_OTA_PAGE` | 30s | 等固件升级页出现超时 |
| `PUSH_WAIT` | 20s | adb push 后等文件写入稳定 |
| `FLASH_WAIT` | 15s | adb reboot 后等摄像头开始重启 |
| `PUSH_COOLDOWN` | 440s | 每次推送卡刷包前的最小间隔，未到就先 `sleep` |

---

## 四、运行流程

### 4.1 启动流程

```
python ota_stress_test.py
        │
        ├── 打印压测参数（设备/固件/轮次）
        ├── 按回车确认
        ├── 自动登录平台 → 获取Token + expiresAt过期时间
        │       └── 失败 → 退出
        ├── 发钉钉通知（压测已启动）
        ├── 启动 adb logcat 抓手机日志（后台）
        ├── 连接手机 uiautomator2
        └── 进入 N 轮循环
```

### 4.2 每轮流程

```
每轮开始
    │
    ├── 检查Token剩余时间 < 1小时 → 自动重新登录
    │
    ├── ─── Step 1：添加验证设备 ───
    │       │
    │       ├── 记录当前最新oudId（基准）
    │       │
    │       ├── addValidateDevice
    │       │       ├── code=0（成功，平台建新记录）
    │       │       │       └── 等最多15s查新oudId
    │       │       │               ├── 找到 → skip_phase1=False
    │       │       │               └── 超时降级 → skip_phase1=True
    │       │       │
    │       │       ├── code=5009（已存在记录，复用）
    │       │       │       └── 直接用当前oudId，skip_phase1=False
    │       │       │
    │       │       └── code=5008（版本不匹配，设备还是新版本）
    │       │               ├── 发钉钉告警
    │       │               ├── push_flash_files() + reboot_camera()
    │       │               ├── 固定等待10分钟（不判断状态，确保卡刷完成）
    │       │               └── 跳过本轮，继续下一轮
    │
    ├── ─── Step 2：App触发OTA升级 ───
    │       │
    │       ├── 回到首页
    │       ├── 下拉刷新 → 进直播（等5s稳定）→ 等弹窗15s → 点「升级」
    │       │       └── 未出现 → 退首页重试（最多5次）
    │       │
    │       └── 等固件升级页 → 点「立即升级」
    │               ├── 先等3s让页面响应
    │               ├── 按钮消失+不在加载中 → OTA开始 ✅
    │               ├── 按钮重新出现（失败弹窗闪过）→ 重试最多3次
    │               └── 卡在加载中>15s → 按3次返回，重走流程（最多2次）
    │
    ├── ─── Step 3：等待OTA完成 ───
    │       │
    │       ├── 阶段1（skip_phase1=False时）：等status变0或2
    │       ├── 阶段2：等status变终态（非0非2）
    │       │       ├── status=1（成功）→ 进Step4
    │       │       └── status=3/4（失败）→ 跳过卡刷，下一轮
    │       └── 超过30分钟 → 放弃本轮，不断电
    │
    ├── ─── Step 4：推送卡刷文件并重启 ───
    │       ├── adb push signature.bin + plinkota.bin → /mnt/sdcard/（遇到 “No space left” 时先删旧 `.bin` 再试）
    │       ├── 等20s写入稳定
    │       ├── push 前查看 `PUSH_COOLDOWN`，若距上次推包不足该时间则先 sleep
    │       └── adb reboot → 等15s开始重启
    │
    ├── ─── Step 5：等待设备重新上线 ───
    │       ├── 轮询 deviceInfo.status==1（最多480s）
    │       └── 上线后等10s让平台稳定收版本
    │
    ├── 记录本轮结果到Excel + 日志
    └── 发钉钉每轮通知
```

### 4.3 主循环保护

- Ctrl+C 手动中断 → 最后一轮不计入统计，正常保存报告

---

## 五、函数说明

### 5.1 登录与认证

**`auto_login() → bool`**
调用 `/api/base/login` 自动登录，获取Token写入请求头，记录 `expiresAt`

**`check_and_refresh_token()`**
每轮开始前检查Token剩余时间，不足1小时自动刷新

### 5.2 平台数据查询

**`get_latest_records() → list`**
获取最新OTA记录。平台按升序排列，最新记录在最后一页：先查total，算最后一页，再查最后一页。所有轮询均调用此函数。

**`api_get_current_oud_id() → int`**
返回当前设备最新记录的oudId，每轮Step1开始时调用记录基准值

**`api_wait_new_oud_id(old_oud_id) → (oud_id, found)`**
等平台创建新OTA记录，最多等15s。found=False时主流程设skip_phase1=True

**`api_wait_ota_complete(oud_id, skip_phase1=False) → dict | None`**
两阶段轮询OTA结果：
- 阶段1：等status变0/2，skip_phase1=True时跳过（降级场景）
- 阶段2：等status变终态
- 超30分钟返回None，不断电

**`api_wait_device_online() → bool`**
轮询deviceInfo.status==1，超480s返回False

**`api_add_validate_device() → (ok, is_new)`**
code=0→(True,True)，code=5009→(True,False)，code=5008→(False,False)

### 5.3 ADB操作

**`push_flash_files() → bool`**
adb push两个卡刷文件到/mnt/sdcard/，等20s写入稳定

**`reboot_camera() → bool`**
adb reboot重启摄像头触发卡刷

### 5.4 App自动化（AppController）

**`go_home()`** — 持续按返回键直到检测到首页特征元素

**`refresh_home()`** — 首页下拉刷新

**`enter_live() → bool`** — 点设备卡片进直播，等5s稳定

**`wait_and_click_upgrade_popup() → bool`** — 等升级弹窗并点「升级」，最多重试5次

**`wait_ota_page_and_start() → str`** — 点「立即升级」，先等3s再检测响应，处理失败弹窗和加载中异常

### 5.5 通知与日志

**`dingtalk_notify(title, content)`** — 发钉钉通知，HMAC-SHA256加签，未配置时静默跳过

**`log(msg)`** — 带时间戳输出，同时写控制台和日志文件

**`start_logcat() / stop_logcat()`** — 后台抓手机logcat

### 5.6 结果记录（ResultLogger）

每轮结束记录，每轮写Excel（中途中断不丢数据）。Excel单Sheet结构：第2行汇总（蓝色加粗）、第3行空行、第4行起每轮明细（成功绿/失败红/其他黄）。手动中断时最后一轮不计入统计。

---

## 六、平台 API

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/base/login` | POST | 登录，返回token和expiresAt |
| `/api/otaUpgrade/addValidateDevice` | POST | 添加验证设备 |
| `/api/otaUpgrade/upgradeRecord` | GET | 查询OTA记录（升序排列） |

**upgradeRecord关键字段**：oudId（记录唯一ID）、completeStatus（0未开始/1成功/2已开始/3失败/4作废）、upgradeStep（正数=进度%/负数=失败原因码）、deviceInfo.status（1=在线）

---

## 七、钉钉通知时机

| 时机 | 内容 |
|------|------|
| 启动后 | 设备/固件/计划轮次 |
| 每轮结束 | 结果/耗时/OTA完成时间/失败原因 |
| 版本不匹配触发卡刷 | 告警并说明等待10分钟 |
| 连续3次卡刷失败 | 异常终止告警 |
| 全部完成 | 成功率/执行轮次汇总 |

---

## 八、异常处理策略

| 异常 | 处理 |
|------|------|
| Token过期 | 每轮前检查，不足1小时自动刷新 |
| code=5008版本不匹配 | 触发卡刷，固定等10分钟，跳过本轮 |
| 连续3次卡刷仍失败 | 钉钉告警+终止 |
| 等新oudId超时 | 降级用旧oudId，跳过阶段1 |
| OTA超540s | 每分钟警告继续等，绝不断电 |
| OTA超30分钟 | 放弃本轮不断电 |
| 弹窗5次未出现 | 跳过本轮 |
| 立即升级失败弹窗闪过 | 重试最多3次 |
| 卡在加载中 | 按3次返回，重走流程，最多2次 |
| 上线超时480s | 记录超时，继续下一轮 |
| 手动中断 | 最后一轮不计入，正常保存 |
| 钉钉限流 | 版本不匹配时不发每轮通知 |

---

## 九、踩坑记录

### 坑1：平台升序排列，page=1拿不到新记录
记录超100条后，`page=1` 只能拿到旧记录，新记录在最后一页。
**修复**：`get_latest_records()` 先查total，算最后一页再查

### 坑2：本地时间戳与服务器时间偏差
用本地时间过滤记录，偏差导致新记录被过滤。
**修复**：改用oudId追踪，不依赖时间戳

### 坑3：code=5009复用旧记录阶段1卡死
code=5009旧记录status=1（终态），阶段1等status变0/2永远等不到。
**修复**：code=5009走阶段1，App点升级后平台把记录从1改成2，能检测到

### 坑4：addValidateDevice成功但平台未建新记录，降级卡死
**完整链条**：卡刷失败设备是新版本 → code=0成功但新记录有延迟 → 15s没找到新oudId → 降级用旧oudId（status=1）→ 阶段1永远等不到 → 卡30分钟
**修复**：found=False时skip_phase1=True直接跳阶段2；code=5008时自动触发卡刷

### 坑5：函数合并导致代码损坏
多次str_replace操作导致多个函数合并成一个。
**修复**：每次出现时手动拆分恢复

### 坑6：弹窗等待时间太短
**修复历程**：等待 7s→15s，重试 3次→5次，进直播稳定等待 3s→5s

### 坑7：App卡在「加载中」
点立即升级后一直加载，脚本误以为OTA开始。
**修复**：加载中超15s按3次返回重走流程

### 坑8：升级失败弹窗一闪而过
按钮重新出现但太快没捕获到。
**修复**：轮询检测按钮是否重新出现，重新出现则重试最多3次

### 坑9：点立即升级后误判失败
点击后2s按钮还在（页面动画未结束），误判失败重试浪费20s。
**修复**：点击后先等3s再开始检测

### 坑10：钉钉限流
卡刷失败连续几十轮每轮发通知，触发限流。
**修复**：版本不匹配时不发每轮通知，连续3次才发一条告警

### 坑11：Token过期
第二天跑时Token已过期，所有接口返回"未登录"。
**修复**：启动自动登录，每轮检查Token，不足1小时自动刷新

### 坑12：卡刷后立即调addValidateDevice，版本未同步
设备刚上线，平台还没收到版本上报就调接口返回code=5008。
**修复**：设备上线后额外等10s再调addValidateDevice

### 坑13：进直播后立即切回首页
App进直播有短暂页面切换，弹窗倒计时已开始但页面还没稳定。
**修复**：进直播后等WAIT_ENTER_LIVE（5s）

### 坑14：卡刷后设备重启两次
设备固件有自动重试机制，卡刷失败会自动重刷一次（正常现象，非bug）。
TIMEOUT_DEVICE_ONLINE设480s足够，偶发可调600s

### 坑15：版本不匹配时连续触发卡刷，设备被反复reboot挂掉
**现象**：检测到版本不匹配后触发卡刷，卡刷后仍失败，下一轮立刻又触发卡刷。连续2次reboot，设备还在上一次卡刷过程中就被再次重启，导致设备OTA卡住
**根本原因**：卡刷后立刻查在线状态=1（设备还没来得及重启断线），误判卡刷完成，重新addValidateDevice仍失败，进入下一轮又触发卡刷
**修复**：版本不匹配时触发卡刷后，**固定等待10分钟**，不判断状态，等够时间卡刷必然完成，之后直接跳过本轮继续下一轮。不再反复重试。

### 坑16：CAMERA_ADB_SERIAL占位符未填，adb reboot发给了手机
**现象**：`CAMERA_ADB_SERIAL = "0123456789abcdef"`（默认占位符未改），adb找不到摄像头，命令发给了手机，手机被重启。摄像头从未收到reboot命令，卡刷从未执行
**影响**：每次触发卡刷实际上在重启手机，连续操作导致手机反复重启，摄像头一直是新版本，压测完全无效
**结论**：启动前必须先 `adb devices` 查摄像头序列号，填入 `CAMERA_ADB_SERIAL`
