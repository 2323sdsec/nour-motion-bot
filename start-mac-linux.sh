#!/bin/bash
cd "$(dirname "$0")"
python3 -m pip install -r requirements.txt
read -p "الصق توكن البوت هنا واضغط Enter: " TELEGRAM_BOT_TOKEN
export TELEGRAM_BOT_TOKEN
python3 bot.py
