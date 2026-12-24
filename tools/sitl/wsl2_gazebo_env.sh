#!/usr/bin/env bash
# WSL2-safe graphics and Gazebo environment for PX4 SITL.
#
# Source this file before launching PX4/Gazebo:
#
#   source tools/sitl/wsl2_gazebo_env.sh            # WSLg acceleration
#   source tools/sitl/wsl2_gazebo_env.sh --headless # physics only
#
# The headless mode is the most reliable choice for multi-vehicle SITL on
# machines where WSLg/OpenGL stalls. The accelerated mode uses Mesa's D3D12
# Gallium driver (override GALLIUM_DRIVER or the adapter name as needed).
#
# This file is intentionally sourceable and never calls `set -e`.

WSL2_HEADLESS="${WSL2_HEADLESS:-0}"
if [[ "${HEADLESS:-0}" == "1" ]]; then
    WSL2_HEADLESS=1
fi

for argument in "$@"; do
    case "$argument" in
        --headless)
            WSL2_HEADLESS=1
            ;;
        --gui|--wslg)
            WSL2_HEADLESS=0
            ;;
    esac
done

if [[ -n "${PX4_DIR:-}" ]]; then
    PX4_HOME="$PX4_DIR"
else
    PX4_HOME="$HOME/PX4-Autopilot"
    export PX4_DIR="$PX4_HOME"
fi

# PX4's Gazebo models and plugins live in the checkout when using a source
# build. Keeping the existing path means additional model directories still
# work for users who source this file themselves.
export GZ_SIM_RESOURCE_PATH="$PX4_HOME/Tools/simulation/gz${GZ_SIM_RESOURCE_PATH:+:$GZ_SIM_RESOURCE_PATH}"
if [[ -d "$PX4_HOME/build/px4_sitl_default/build_gz_plugins" ]]; then
    export GZ_SIM_SYSTEM_PLUGIN_PATH="$PX4_HOME/build/px4_sitl_default/build_gz_plugins${GZ_SIM_SYSTEM_PLUGIN_PATH:+:$GZ_SIM_SYSTEM_PLUGIN_PATH}"
fi

if [[ "$WSL2_HEADLESS" == "1" ]]; then
    # gz sim runs server-only; PX4's start scripts honour HEADLESS=1 and
    # skip the GUI/client process entirely.
    export HEADLESS=1
    unset DISPLAY
else
    # WSLg exposes a D3D12-backed Mesa driver. These are defaults only:
    # override MESA_D3D12_DEFAULT_ADAPTER_NAME with the adapter reported
    # by `vulkaninfo` or `wsl.exe --list` on the host.
    export GALLIUM_DRIVER="${GALLIUM_DRIVER:-d3d12}"
    export MESA_D3D12_DEFAULT_ADAPTER_NAME="${MESA_D3D12_DEFAULT_ADAPTER_NAME:-Microsoft Basic Render Driver}"
    unset HEADLESS
fi

# Keep the server process bound to loopback unless the caller opted out.
export GZ_IP="${GZ_IP:-127.0.0.1}"
export GZ_PARTITION="${GZ_PARTITION:-aegis-sitl}"
