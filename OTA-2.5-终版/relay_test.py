"""
继电器测试脚本
COM 口从 config.py 读取，无需单独修改
运行后继电器会：断电 3 秒 → 上电
"""

import serial
import time
import config

print(f"连接继电器 {config.RELAY_PORT}...")

# 1路开 = 上电，1路关 = 断电（来源：模块指令表）
CMD_ON  = bytes([0xA0, 0x01, 0x01, 0xA2])   # 1路开 = 上电
CMD_OFF = bytes([0xA0, 0x01, 0x00, 0xA1])   # 1路关 = 断电

# 备用命令（部分模块不同，若无响应请取消注释）
# CMD_ON  = bytes([0xFF, 0x01, 0x01])
# CMD_OFF = bytes([0xFF, 0x01, 0x00])

try:
    ser = serial.Serial(config.RELAY_PORT, config.RELAY_BAUDRATE, timeout=1)
    time.sleep(0.5)
    print("已连接")

    print("发送断电指令...")
    ser.write(CMD_OFF)   # 1路关 = 断电
    print("继电器应已断电，等待 3 秒...")
    time.sleep(3)

    print("发送上电指令...")
    ser.write(CMD_ON)    # 1路开 = 上电
    print("继电器应已上电")

    ser.close()
    print("\n✅ 测试完成，请确认摄像头确实断电后重新上电")

except serial.SerialException as e:
    print(f"❌ 串口错误: {e}")
    print(f"请检查：")
    print(f"  1. config.py 中 RELAY_PORT = '{config.RELAY_PORT}' 是否正确")
    print(f"  2. 继电器 USB 是否插入 PC")
    print(f"  3. CH340 驱动是否已安装（设备管理器查看）")
