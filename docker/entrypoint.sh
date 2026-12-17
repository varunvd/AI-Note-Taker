#!/bin/sh
# Start a virtual display and a virtual sound card for the meeting bot.
set -e

Xvfb :99 -screen 0 1280x800x24 -nolisten tcp >/dev/null 2>&1 &

pulseaudio --start --exit-idle-time=-1 --disallow-exit
# Everything the bot's browser plays goes to the "meetbot" sink;
# ffmpeg records its monitor source (RECORDING_AUDIO_INPUT=pulse:meetbot.monitor).
pactl load-module module-null-sink sink_name=meetbot sink_properties=device.description=meetbot >/dev/null
pactl set-default-sink meetbot

exec "$@"
