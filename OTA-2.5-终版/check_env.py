"""
环境检查脚本 — 运行主脚本之前先跑这个
"""

import subprocess
import sys
import config

print("=" * 50)
print("OTA 自动化压测 — 环境检查")
print("=" * 50)

errors = []

# ── 1. Python 依赖 ───────────────────────────────────────────
print("\n[1] 检查 Python 依赖...")
for dep in ["serial", "requests", "uiautomator2", "pandas", "openpyxl"]:
    try:
        __import__(dep)
        print(f"  ✅ {dep}")
    except ImportError:
        print(f"  ❌ {dep} — 请运行: pip install {dep}")
        errors.append(f"缺少依赖: {dep}")

# ── 2. ADB + 手机连接 ────────────────────────────────────────
print("\n[2] 检查 ADB 和手机连接...")
try:
    result = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10)
    lines  = [l for l in result.stdout.splitlines() if "\t" in l]
    if lines:
        for l in lines:
            print(f"  ✅ 已连接设备: {l}")
    else:
        print("  ❌ 未检测到 ADB 设备 — 请确认手机开启 USB 调试并已连接")
        errors.append("ADB 无设备")
except FileNotFoundError:
    print("  ❌ ADB 未找到 — 请确认 Android Platform Tools 已加入 PATH")
    errors.append("ADB 未安装")

# ── 3. COM 口检查 ────────────────────────────────────────────
print("\n[3] 检查 COM 口...")
try:
    import serial.tools.list_ports
    ports = list(serial.tools.list_ports.comports())
    if ports:
        for p in ports:
            mark = " ← 继电器（config.py 配置）" if p.device == config.RELAY_PORT else ""
            print(f"  📡 {p.device} — {p.description}{mark}")
        # 确认配置的继电器 COM 口存在
        port_names = [p.device for p in ports]
        if config.RELAY_PORT in port_names:
            print(f"  ✅ 继电器 COM 口 {config.RELAY_PORT} 已找到")
        else:
            print(f"  ❌ 继电器 COM 口 {config.RELAY_PORT} 未找到，请检查 config.py 中 RELAY_PORT")
            errors.append(f"继电器 {config.RELAY_PORT} 未找到")
    else:
        print("  ❌ 未发现任何 COM 口 — 请检查继电器 USB 是否插入")
        errors.append("无 COM 口设备")
except Exception as e:
    print(f"  ❌ 串口检查失败: {e}")

# ── 4. config.py 关键配置检查 ────────────────────────────────
print("\n[4] 检查 config.py 配置...")
if config.X_TOKEN.startswith("在这里"):
    print("  ❌ X_TOKEN 未填写 — 请从浏览器 Network 面板复制")
    errors.append("X_TOKEN 未配置")
else:
    print(f"  ✅ X_TOKEN 已填写（前20字符：{config.X_TOKEN[:20]}...）")

print(f"  ℹ️  设备ID    : {config.DEVICE_ID}")
print(f"  ℹ️  OTA任务ID : {config.OU_ID}")
print(f"  ℹ️  旧固件    : {config.OLD_FIRMWARE}")
print(f"  ℹ️  新固件    : {config.NEW_FIRMWARE}")
print(f"  ℹ️  压测轮数  : {config.TOTAL_ROUNDS}")

# ── 5. SD 卡提示 ─────────────────────────────────────────────
print("\n[5] SD 卡确认（人工核查）...")
print("  ℹ️  SD 卡在摄像头内部，请人工确认以下三个文件已放入根目录：")
print("      - signature.bin")
print("      - plinkota.bin")
print("      - factory_test  （空文件）")

# ── 总结 ─────────────────────────────────────────────────────
print("\n" + "=" * 50)
if not errors:
    print("✅ 所有检查通过！可以运行：python ota_stress_test.py")
else:
    print(f"❌ 发现 {len(errors)} 个问题：")
    for e in errors:
        print(f"   - {e}")
print("=" * 50)
