#!/usr/bin/env bash
cd "$(dirname "$0")"
python3 -c "import tkinter,sys; assert sys.version_info >= (3,10)" || {
  echo "Установите python и tk: sudo pacman -S python tk"
  exit 1
}
python3 studio.py