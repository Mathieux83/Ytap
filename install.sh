#!/bin/sh
set -eu

# Debian/Ubuntu helper; other systems should follow the README prerequisites.
sudo apt-get update
sudo apt-get install -y pipx mpv
pipx ensurepath
pipx install ytap

printf "%s\n" "Ytap installed. Restart your terminal if the 'ytap' command is not on PATH."