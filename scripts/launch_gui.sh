#!/usr/bin/env bash
set -euo pipefail

RUN_ID="${1:-smoke_01}"
ORFS_FLOW="/OpenROAD-flow-scripts/flow"
RES_DIR="${ORFS_FLOW}/results/nangate45/gcd/${RUN_ID}"
LIB_DIR="${ORFS_FLOW}/platforms/nangate45/lib"

if [[ ! -f "${RES_DIR}/6_final.odb" ]]; then
  echo "Error: ${RES_DIR}/6_final.odb not found."
  exit 1
fi

# Start virtual X11 display + noVNC on port 6080 if not already running
if ! pgrep -x Xvfb >/dev/null; then
  Xvfb :1 -screen 0 1440x900x24 >/tmp/xvfb.log 2>&1 &
  sleep 1
  DISPLAY=:1 fluxbox >/tmp/fluxbox.log 2>&1 &
  x11vnc -display :1 -nopw -forever -shared -rfbport 5900 >/tmp/x11vnc.log 2>&1 &
  websockify --web=/usr/share/novnc/ 6080 localhost:5900 >/tmp/novnc.log 2>&1 &
  sleep 1
fi

# Build Tcl bootstrap script to load the completed run into OpenROAD GUI
TCL_INIT="/tmp/openroad_gui_${RUN_ID}.tcl"
{
  for lib in "${LIB_DIR}"/*.lib; do
    echo "read_liberty \"${lib}\""
  done
  echo "read_db \"${RES_DIR}/6_final.odb\""
  echo "read_sdc \"${RES_DIR}/6_final.sdc\""
  if [[ -f "${RES_DIR}/6_final.spef" ]]; then
    echo "read_spef \"${RES_DIR}/6_final.spef\""
  fi
} > "${TCL_INIT}"

echo "==> Launching live OpenROAD GUI for ${RUN_ID} on Port 6080..."
echo "==> Open Port 6080 in Codespaces -> click vnc.html -> Connect"
source /OpenROAD-flow-scripts/env.sh
DISPLAY=:1 openroad -gui "${TCL_INIT}" >/tmp/openroad_gui.log 2>&1 &
