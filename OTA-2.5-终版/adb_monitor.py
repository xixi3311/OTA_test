"""
简单的 ADB 监控脚本，用于观察摄像头在卡刷过程中是否保持连接。
每隔几秒打印 `adb devices`、`adb get-state` 的值并写入日志。
"""

import subprocess
import time
from datetime import datetime

import config

INTERVAL = 5
LOG_PATH = "adb_monitor.log"


def log(msg: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_adb(cmd):
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except Exception as exc:
        log(f"ADB 命令 {cmd} 执行失败：{exc}")
        return None


def monitor():
    log("开始监控 ADB 连接...")
    last_devices = ""
    while True:
        dev_proc = run_adb(["adb", "devices"])
        state_proc = run_adb(["adb", "-s", config.ADB_DEVICE_SERIAL, "get-state"])
        if dev_proc:
            devices = dev_proc.stdout.strip()
            if devices != last_devices:
                log("adb devices 输出发生变化：")
                log(devices)
                last_devices = devices
            else:
                log("adb devices 结果未变")
        if state_proc:
            state = state_proc.stdout.strip()
            log(f"get-state: {state or '<空>'}")
        time.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        monitor()
    except KeyboardInterrupt:
        log("ADB 监控被手动终止")
