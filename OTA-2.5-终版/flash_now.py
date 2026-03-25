"""
flash_now.py — 手动触发卡刷恢复旧版本
直接 push 卡刷文件到摄像头 SD 卡并 reboot

用法：
    python flash_now.py

只需修改下面的配置区域，不依赖其他文件
"""

import subprocess
import time
import sys

# ============================================================
# ⚠️ 配置区域 — 只需改这里
# ============================================================

CAMERA_ADB_SERIAL = "0123456789abcdef"      # 摄像头序列号（adb devices查看）
FLASH_SIGNATURE   = r"D:\OTA\signature.bin" # 本地 signature.bin 路径
FLASH_PLINKOTA    = r"D:\OTA\plinkota.bin"  # 本地 plinkota.bin 路径
OLD_FIRMWARE      = "SO4_16NRALXSW3QA_V1.0.27_260317"  # 卡刷目标版本（仅用于显示）
PUSH_WAIT         = 15                      # push完成后等待写入稳定（秒）

# ============================================================

def run(cmd, desc):
    print(f"  → {desc}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        print(f"  ❌ 失败: {result.stderr.strip()}")
        return False
    print(f"  ✅ 成功")
    return True

print("=" * 45)
print("🔧  手动卡刷恢复旧版本")
print("=" * 45)
print(f"  摄像头ADB : {CAMERA_ADB_SERIAL}")
print(f"  目标版本  : {OLD_FIRMWARE}")
print(f"  signature : {FLASH_SIGNATURE}")
print(f"  plinkota  : {FLASH_PLINKOTA}")
print()
input("  确认无误，按回车开始...")
print()

# 1. 检查设备连接
print("[1/4] 检查摄像头ADB连接...")
result = subprocess.run(
    ["adb", "-s", CAMERA_ADB_SERIAL, "shell", "echo ok"],
    capture_output=True, text=True, timeout=10
)
if result.returncode != 0 or "ok" not in result.stdout:
    print(f"  ❌ 摄像头 {CAMERA_ADB_SERIAL} 未连接，请检查USB")
    sys.exit(1)
print(f"  ✅ 摄像头已连接")

# 2. Push 文件
print("\n[2/4] 推送卡刷文件...")
ok1 = run(
    ["adb", "-s", CAMERA_ADB_SERIAL, "push", FLASH_SIGNATURE, "/mnt/sdcard/signature.bin"],
    "signature.bin → /mnt/sdcard/"
)
ok2 = run(
    ["adb", "-s", CAMERA_ADB_SERIAL, "push", FLASH_PLINKOTA, "/mnt/sdcard/plinkota.bin"],
    "plinkota.bin  → /mnt/sdcard/"
)
if not (ok1 and ok2):
    print("\n❌ 文件推送失败，已中止")
    sys.exit(1)

# 3. 等写入稳定
print(f"\n[3/4] 等待文件写入稳定 ({PUSH_WAIT}s)...")
time.sleep(PUSH_WAIT)

# 4. Reboot
print("\n[4/4] 发送重启命令...")
ok = run(
    ["adb", "-s", CAMERA_ADB_SERIAL, "reboot"],
    "adb reboot"
)
if not ok:
    print("\n❌ 重启失败")
    sys.exit(1)

print()
print("✅ 卡刷已触发！摄像头正在重启...")
print(f"   卡刷约需 6 分钟，完成后固件将恢复为: {OLD_FIRMWARE}")
