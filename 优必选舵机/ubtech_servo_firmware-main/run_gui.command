#!/bin/bash
# macOS 双击运行【舵机上位机】（单舵机调试 / 总线总览 / 烧录固件 三页）
# 双击若报「没有正确的访问权限」→ 在终端里执行一次：  chmod +x run_gui.command
cd "$(dirname "$0")" || exit 1

PY="${PYTHON:-python3}"

hold() {                       # 双击启动时窗口别一闪而过
  echo
  read -n 1 -s -r -p "按任意键关闭这个窗口…"
  echo
}

if ! $PY -c "import tkinter" >/dev/null 2>&1; then
  echo "== 这个 python3 没有 tkinter（起不了窗口）=="
  echo "  推荐装 python.org 版（自带 Tk 8.6）： https://www.python.org/downloads/macos/"
  echo "  Homebrew 的 python 要另外装： brew install python-tk"
  hold; exit 1
fi

if ! $PY -c "import serial" >/dev/null 2>&1; then
  echo "== 缺 pyserial（读串口要用）=="
  echo "    $PY -m pip install --user pyserial"
  hold; exit 1
fi

if [ ! -f "舵机使用说明书.html" ] && [ ! -f "舵机使用说明书.md" ]; then
  echo "（提示：同目录没找到说明书 —— 界面里的【📖 说明书】按钮会打不开）"
fi
if [ ! -x /opt/homebrew/bin/openocd ]; then
  echo "（提示：没找到 /opt/homebrew/bin/openocd —— 第 3 页烧录要用它，"
  echo "  装法： brew install open-ocd）"
fi

echo "启动舵机上位机…（关掉本窗口或 Ctrl+C 结束）"
$PY scs_gui.py "$@"
code=$?
if [ $code -ne 0 ]; then
  echo
  echo "== 上位机退出（代码 $code），把上面的报错贴给开发者 =="
  hold
fi
exit $code
