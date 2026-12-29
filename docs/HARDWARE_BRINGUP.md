# Bamako 5-Drone Hardware Bring-Up

This document is the field bring-up reference for the five-airframe
Bamako swarm described by [`configs/bamako-swarm.json`](../configs/bamako-swarm.json).
It covers five airframes across four companion-computer board designs:

| Vehicle | Role | Companion board | MAVLink system | Terminal guidance |
|---|---|---|---|---|
| `sentinel_1` | Sentinel | NVIDIA Jetson Orin Nano Super 8GB | 1 | none |
| `sentinel_2` | Sentinel | Arduino UNO Q 4GB | 2 | none |
| `interceptor_1` | Interceptor | Raspberry Pi 5 8GB | 3 | `aegis-edge-pi5.service` |
| `interceptor_2` | Ground-guided interceptor | ESP32-S3-DevKitC-1 | 4 | none (`handoff_range_m: 0.0`) |
| `interceptor_3` | Interceptor | Arduino UNO Q 4GB | 5 | `aegis-edge-unoq.service` |

The site origin is the Bamako range anchor:

```text
12.6392 N, 8.0029 W, 340.0 m AMSL
```

The coordinates are the ENU origin only. They are not a flight authorization,
an ANAC clearance, or a guarantee that the configured operating volume is
legally usable.

> **Countermeasure boundary.** Aegis does not actuate a physical effector.
> `MAVLinkDrone.engage_target` deliberately raises `NotImplementedError`.
> If a physical RF jammer, net launcher, or other payload is installed, it is
> a separately controlled, separately authorized device. Do not describe a
> simulated engagement as a live kinetic/RF event.

## 1. Mandatory safety rules before connecting power

1. **Remove all propellers.** No bench procedure in this document is allowed
   with propellers fitted. Secure the airframe so it cannot move, and keep
   clear of the motor arcs.
2. Use a current-limited bench supply or a smoke-stopper lead for first power.
   Measure every BEC output with a multimeter before connecting a companion
   board.
3. Verify common ground and TX/RX crossover before connecting a UART. Never
   connect a 5 V BEC rail to a 3.3 V UART pin.
4. **Never** feed companion power from the PX4 `TELEM2` pin 1 (`VCC +5 V`)
   while the companion also has its own BEC. Two 5 V sources must not fight
   through a UART cable.
5. Disconnect or safe any physical effector and RF transmitter before bench
   tests.
6. Do not arm, take off, or fly until the full section 7 bench-safety
   checklist and section 9 ANAC Mali checklist have been completed and signed
   by the responsible safety pilot.

### 1.1 `AEGIS_ALLOW_UNSAFE_FLIGHT` rules

`AEGIS_ALLOW_UNSAFE_FLIGHT` is a **bench-only** policy marker, never a flight
mode and never an arming bypass. The current repository has no code path that
reads it; it does not disable Aegis authority, ROE, PX4 failsafes, or RC
override. Do not rely on it to make an unsafe vehicle safe.

The allowed rules are:

- It must remain unset for every flight and for every systemd service.
- It may be set only in an interactive bench shell, only with all propellers
  removed, with the airframe restrained and on a current-limited supply.
- Never put it in `/etc/aegis/*.env`, `/etc/default`, a systemd `Environment=`,
  or a shell profile.
- Unset it before leaving the bench (`unset AEGIS_ALLOW_UNSAFE_FLIGHT`) and
  verify a fresh shell cannot see it.
- The two shipped edge units both unset the variable and refuse to start if an
  environment file injects it. That fail-closed check is intentional.

```bash
# Bench shell only; props removed and airframe restrained.
export AEGIS_ALLOW_UNSAFE_FLIGHT=1
# Run the bench harness here only.
unset AEGIS_ALLOW_UNSAFE_FLIGHT
```

```bash
# Flight-shell check: both commands should produce no value.
env | grep AEGIS_ALLOW_UNSAFE_FLIGHT || true
systemctl show -p UnsetEnvironment aegis-edge-pi5 aegis-edge-unoq
```

If a local bench harness uses the marker, it is responsible for the unsafe
behavior it enables. The checked-in Aegis runtime does not.

## 2. Shared PX4 TELEM2 Interface and Wiring Pinouts

All vehicles use PX4 `TELEM2` as the companion link. Use a 6-pin Pixhawk
connector; the standard TELEM1/TELEM2 pinout is:

| Pin | Signal | Direction | Voltage | Connect to companion |
|---:|---|---|---|---|
| 1 | VCC | power out | +5 V | **Do not connect** when the companion has its own BEC |
| 2 | TX (out) | PX4 to companion | 3.3 V TTL | Companion RX |
| 3 | RX (in) | Companion to PX4 | 3.3 V TTL | Companion TX |
| 4 | CTS (in) | flow control | 3.3 V | leave unconnected |
| 5 | RTS (out) | flow control | 3.3 V | leave unconnected |
| 6 | GND | reference | 0 V | Companion GND |

The link is **3.3 V TTL**, 921600 baud, 8N1, no hardware flow control. Cross
TX to RX. Do not use the TELEM2 5 V pin to power the companion; use the
dedicated BEC described in section 3.

### 2.1 PX4 parameters

Set these on each flight controller before connecting the companion. Use the
first free MAVLink instance if `MAV_0` is already assigned to a telemetry
radio. The examples below use MAVLink instance 1 for `TELEM2`.

| Parameter | Value | Why |
|---|---|---|
| `MAV_SYS_ID` | 1, 2, 3, 4, 5 respectively | Must match the table at the top of this document and the Aegis target-system arguments |
| `MAV_1_CONFIG` | `TELEM2` | Route the MAVLink instance to the TELEM2 UART |
| `MAV_1_MODE` | `Onboard` (`2`) | Companion mode; normal GCS telemetry belongs on another instance |
| `SER_TEL2_BAUD` | `921600` | Actual UART baud rate for TELEM2 |
| `MAV_1_RATE` | `0` | Automatic stream-rate cap (PX4 derives a usable cap from the baud rate) |
| `MAV_1_FORWARD` | `0` if present on your PX4 build | Do not forward this link to another MAVLink port |

Reboot PX4 after changing MAVLink instance parameters. Verify with the
parameter list (or `param show MAV_1*` / `param show SER_TEL2_BAUD`) that only
one instance owns `TELEM2`. Do not set `SYS_COMPANION` on current PX4 builds;
use the MAVLink instance configuration.

The Aegis edge daemon must be told the same system ID with
`--target-system`. `interceptor_1` uses system 3 and `interceptor_3` uses
system 5. `interceptor_2` uses system 4 and is driven from C2 only.

### 2.2 Cable and harness rules

- Use twisted-pair or short shielded conductors for TX/RX/GND; keep the UART
  away from ESC phase wires, video transmitters, and high-current battery
  leads.
- Connect GND on every companion. A signal ground is not optional.
- Keep the PX4-side 5 V pin insulated and unused. Label the harness
  `TELEM2 - 3V3 ONLY - NO VCC`.
- Add strain relief at the connector and do not route a serial harness through
  a hinge or propeller guard.

## 3. BEC Power Budgets and Distribution

Compact BEC power budgets: `sentinel_1` uses a 19V/4A buck converter;
`sentinel_2` and `interceptor_3` each use a 5.1V/3A UBEC; `interceptor_1`
uses a 5.1V/5A UBEC plus an active cooler; `interceptor_2` uses a
5V/1A UBEC.

### 3.1 Distribution topology

```text
Flight battery
  |
  +-- main fuse / safety switch
        |
        +-- 19V / 4A buck converter ----> sentinel_1 Jetson (and its rated gimbal rail)
        |
        +-- 5.1 V / 3A UBEC ------------> sentinel_2 UNO Q
        |
        +-- 5.1 V / 3A UBEC ------------> interceptor_3 UNO Q
        |
        +-- 5.1 V / 5A UBEC ------------> interceptor_1 Raspberry Pi 5 + cooler
        |
        +-- 5.0 V / 1A UBEC ------------> interceptor_2 ESP32-S3
```

Use one BEC per companion board. Do not parallel two BECs onto one rail
without an appropriate ORing/current-sharing design. Use a star-ground point
at the power distribution board and keep the UART signal grounds separate
from motor-current returns.

### 3.2 BEC and load budget

The figures below are planning values for a single-board installation. Measure
the actual load before flight; a bench current clamp is the authority.

| Vehicle / board | Output rail | Supply | Nominal load | Peak allowance | Headroom / notes |
|---|---|---:|---:|---:|---|
| `sentinel_1` Jetson Orin Nano Super | 19 V | 19 V / 4 A (76 W) | 28-40 W (Jetson, carrier, fan, storage) | ~55 W including a fixed EO/IR gimbal on the same rail | ~21 W; use a dedicated 12 V gimbal BEC if the gimbal is not rated for 19 V |
| `sentinel_2` UNO Q | 5.1 V | 5.1 V / 3 A (15.3 W) | 8-11 W | 13 W with one UVC camera | ~2 W; no unpowered USB hub |
| `interceptor_3` UNO Q | 5.1 V | 5.1 V / 3 A (15.3 W) | 9-12 W | 14 W with one UVC camera | small margin; keep camera and Wi-Fi bursts within 3 A |
| `interceptor_1` Raspberry Pi 5 | 5.1 V | 5.1 V / 5 A (25.5 W) | 12-18 W | 23 W including active cooler and CSI camera | ~2.5 W; use the official 5 A class of supply |
| `interceptor_2` ESP32-S3 | 5.0 V | 5.0 V / 1 A (5 W) | ~1 W | 2.5 W during Wi-Fi transmit | ample; keep antenna away from GPS/RC |

- The Jetson rail is a **buck converter**, not a 5 V BEC. Confirm input range
  against the chosen battery pack and verify polarity before connecting the
  Jetson.
- Fuse the input of each converter at approximately 1.5-2 times its worst-case
  input current. An output rating is not a fuse and does not protect a shorted
  harness.
- The two UNO Q boards each get their own 3 A UBEC. Do not share one 3 A output
  between `sentinel_2` and `interceptor_3`.
- Fit a bulk capacitor at each BEC output and keep the ground return short.
  Keep BEC outputs away from actuator/servo supplies.
- Measure no-load and loaded output before connecting a board. Target:
  19.0 V +/- 0.2 V for the Jetson, 5.1 V +/- 0.1 V for the 5.1 V rails, and
  5.0 V +/- 0.1 V for the ESP32.

## 4. Vehicle bring-up

### 4.1 `sentinel_1` - Jetson Orin Nano Super 8GB

#### Power and wiring

- Feed the Jetson from the 19 V / 4 A buck converter through a 5 A fuse.
- Do not power the Jetson from the PX4 TELEM2 5 V pin.
- Connect PX4 TELEM2 TX (pin 2) to Jetson header pin 10 (UART RX).
- Connect PX4 TELEM2 RX (pin 3) to Jetson header pin 8 (UART TX).
- Connect TELEM2 GND (pin 6) to a Jetson header ground (pin 6).
- Leave TELEM2 pins 1, 4, and 5 unconnected.
- The common Orin Nano 40-pin mapping places UART1 on pins 8/10. Verify the
  actual device-tree mapping on the installed JetPack image; on some images
  UART1 is enumerated as a different `ttyTHS*` node. The service/config must
  name the node that actually exists, while the requested Aegis device is
  `/dev/ttyTHS1`.
- Disable any `nvgetty`/serial-console owner on the selected UART and add the
  `aegis` service user to `dialout`:

```bash
sudo systemctl disable --now nvgetty 2>/dev/null || true
sudo usermod -aG dialout aegis
ls -l /dev/ttyTHS*
stty -F /dev/ttyTHS1 921600 raw -echo
```

The Aegis service is not an edge daemon: `sentinel_1` has no
`TERMINAL_HANDOFF` authority. Its Jetson integration is the EO/IR camera and
detector path, not `aegis.edge`. Do not install the UNO Q or Pi 5 edge unit on
the Jetson.

#### TensorRT FP16 engine

The TensorRT FP16 yolo11n_uav.engine export command must run **on the
Jetson**; a TensorRT engine is tied to the target CUDA, TensorRT, and GPU
stack. The portable repository artifact is
`models/yolo11n_uav.onnx`; use the trained `.pt` when it is available.

```bash
source /opt/aegis/venv/bin/activate
cd /opt/aegis/app

# Preferred: trained checkpoint.  yolo11n_uav.engine is produced beside it.
yolo export model=/opt/aegis/models/yolo11n_uav.pt \
  format=engine imgsz=640 half=True device=0

# If only the checked-in portable ONNX is available:
yolo export model=/opt/aegis/models/yolo11n_uav.onnx \
  format=engine imgsz=640 half=True device=0
```

`half=True` requests FP16. Validate the engine with the TensorRT version
installed on the Jetson:

```bash
trtexec --loadEngine=/opt/aegis/models/yolo11n_uav.engine \
  --shapes=images:1x3x640x640
```

If the exported filename differs (`yolo11n_uav.onnx.engine`, for example),
rename it to `/opt/aegis/models/yolo11n_uav.engine`:

```bash
mv /opt/aegis/models/yolo11n_uav.onnx.engine \
  /opt/aegis/models/yolo11n_uav.engine
```

Do not copy a desktop engine to the Jetson. The repository-native training/export entry point also
supports this workflow:

```bash
python tools/vision/train_detector.py \
  --data data/datasets/prepared-uav/dataset.yaml \
  --epochs 100 --device 0 --name uav-yolo11n --export-engine
```

That writes `best.engine` under
`runs/vision/train/uav-yolo11n/weights/`; copy it to the stable deployment
path if you use that route.

#### EO/IR gimbal setup

- Mechanically isolate the gimbal from the airframe with the supplied dampers.
  Set yaw zero forward along the airframe centerline and level the gimbal IMU.
- Supply the gimbal from its rated rail. If it is not rated for 19 V, use a
  separate fused regulator; do not assume the Jetson carrier rail can power it.
- The shipped Bamako configuration describes the gimbal camera as
  `rate_hz: 25.0` and `mount_pitch_deg: -30.0`. The negative mount pitch points
  the optical axis below the airframe. Confirm the sign by looking at the
  image/attitude pairing, not by reading the number alone.
- If the gimbal exposes a UVC stream, identify it with `v4l2-ctl --list-devices`
  and verify 25 Hz capture. If it is HDMI/SDI, use a capture card; if it is an
  IP/RTSP camera, verify the URL and timestamp behavior. The camera path used
  by the deployment must ultimately be visible to the detector process.
- Aegis's shipped config models the sensor as a fixed mount with the recorded
  pitch; this repository does not contain a gimbal-control driver that slews
  the head and feeds corrected attitude back into the camera projection. If a
  moving gimbal is required, develop and validate that binding separately. Do
  not arm on the assumption that target tracking already drives the gimbal.

Use `/dev/aegis-eoir` as a stable udev alias if the camera is re-enumerated at
boot. Example rule (replace the VID/PID with `lsusb` values):

```udev
SUBSYSTEM=="video4linux", ATTRS{idVendor}=="xxxx", ATTRS{idProduct}=="yyyy", SYMLINK+="aegis-eoir", MODE="0660", GROUP="video"
```

### 4.2 `sentinel_2` and `interceptor_3` - Arduino UNO Q 4GB + 32GB eMMC

Both vehicles use the same board and BEC. They have different roles:

- `sentinel_2` is a sensor platform at system ID 2. It does not run
  `aegis.edge` and has no terminal handoff.
- `interceptor_3` is at system ID 5, has
  `handoff_range_m: 75.0`, and runs `aegis-edge-unoq.service` at 25 Hz,
  `nav_gain 4.2`, `max_speed 42.0`, and `max_vertical_speed 22.0`.

#### Power, eMMC, and Linux setup

- Power each UNO Q from its own 5.1 V / 3 A UBEC through a 3 A fuse.
- Use a power-only USB-C cable or the board's documented 5 V input; do not
  backfeed the UBEC into a host data port.
- Flash the Linux image to the 32 GB eMMC, expand the root partition, and
  verify free space before installing OpenCV/model weights:

```bash
lsblk -f
df -h /
sudo fstrim /
```

The stock UNO Q presents `/dev/ttyHS1` as the Linux-to-STM32 Bridge UART. The
`arduino-router` service owns it by default and the stock Bridge expects
115200 baud. It is **not** a spare external UART header.

To use the requested `/dev/ttyHS1` path for a 921600 baud PX4 companion link,
you must load validated STM32 bridge firmware that exposes the PX4 UART and
forwards it over the Bridge, and stop the stock router on Linux. On a stock
board, do not wire TELEM2 directly to the Arduino D0/D1 pins expecting
`/dev/ttyHS1`: D0/D1 are MCU-side USART1 pins, and the JCTL connector is a
1.8 V debug console, not a 3.3 V TELEM2 port. If a direct-wired alternative is
needed, use a 3.3 V USB-UART adapter on the UNO Q USB host and change the
service's `--mavlink` device to the resulting `/dev/ttyUSB*`; do not connect a
3.3 V TELEM2 signal to the 1.8 V JCTL pins.

For the requested `ttyHS1` deployment, stop and disable the stock owners before
starting an edge service. The unit also declares them as conflicts:

```bash
sudo systemctl disable --now \
  arduino-router-serial.path \
  arduino-router-serial.service \
  arduino-router.service \
  arduino-app-cli.service
sudo systemctl mask arduino-router-serial.path 2>/dev/null || true
```

Confirm before flight that the custom firmware, not the stock Bridge, owns the
port. The service would otherwise fail closed at
`ExecStartPre=/usr/bin/test -r /dev/ttyHS1` or fail immediately when the
daemon opens the UART.

#### UVC global-shutter USB camera setup

Use one UVC global-shutter camera per board:

```bash
lsusb
v4l2-ctl --list-devices
v4l2-ctl -d /dev/video0 --list-formats-ext
v4l2-ctl -d /dev/video0 \
  --set-fmt-video=width=640,height=480,pixelformat=YUYV
v4l2-ctl -d /dev/video0 --stream-mmap --stream-count=30
```

- `sentinel_2`: aim the camera at the patrol sector with the configured
  `mount_pitch_deg: -30.0` and `rate_hz: 12.0`.
- `interceptor_3`: nose camera, `mount_pitch_deg: 0.0`; its camera metadata is
  12 Hz and its terminal control loop is 25 Hz. The larger 25 Hz edge setting
  is the guidance loop, not a claim that the UVC camera captures at 25 fps.
- Keep the UVC camera off a shared unpowered USB hub. Confirm the camera
  remains present across a reboot; if not, create a udev alias from the
  `idVendor`/`idProduct` shown by `udevadm info -q property -n /dev/video0`.
- The service uses `/dev/video0`; if the board enumerates the camera elsewhere,
  create the alias and change the `--camera` argument in the unit or a
  drop-in override. Verify before disabling the unit's start condition.

Install `aegis-edge-unoq.service` only on `interceptor_3`. It targets system ID
5 and assumes the camera is `/dev/video0`; installing it on `sentinel_2` would
give the sentinel an interceptor terminal-guidance service and is wrong.

### 4.3 `interceptor_1` - Raspberry Pi 5 8GB

#### Power and thermal

- Power the Pi 5 from a dedicated 5.1 V / 5 A UBEC through a 5 A fuse.
- Fit the active cooler and confirm it is running. Do not power the Pi 5 from
  the PX4 TELEM2 5 V pin or from an unpowered USB hub.
- Measure the 5.1 V rail under load; the Pi 5 is sensitive to supply droop when
  the CPU is running NCNN inference and the camera is streaming.

#### UART configuration

Edit `/boot/firmware/config.txt`:

```ini
enable_uart=1
dtoverlay=disable-bt
```

Then remove the serial console use of UART0 from
`/boot/firmware/cmdline.txt` (leave the rest of the kernel command line intact)
and disable the serial login:

```bash
sudo systemctl disable --now serial-getty@ttyAMA0.service
# Remove only the console=serial0,115200 token from cmdline.txt.
sudo editor /boot/firmware/cmdline.txt
sudo reboot
```

After reboot verify `/dev/ttyAMA0` exists and is usable at 921600:

```bash
ls -l /dev/ttyAMA0
sudo usermod -aG dialout aegis
stty -F /dev/ttyAMA0 921600 raw -echo
```

Wire PX4 TELEM2 pin 2 (TX) to Raspberry Pi header pin 10 (GPIO15/RXD, UART RX),
TELEM2 pin 3 (RX) to header pin 8 (GPIO14/TXD, UART TX), and TELEM2 pin 6 (GND)
to header pin 6 (GND). Leave TELEM2 VCC, CTS, and RTS unconnected.

#### NCNN export command for the Pi 5

```bash
source /opt/aegis/venv/bin/activate
cd /opt/aegis/app
python -m pip install ncnn

# Preferred from the trained checkpoint:
yolo export model=/opt/aegis/models/yolo11n_uav.pt \
  format=ncnn imgsz=640

# Portable fallback from the checked-in ONNX:
yolo export model=/opt/aegis/models/yolo11n_uav.onnx \
  format=ncnn imgsz=640
```

Ultralytics writes a directory such as `yolo11n_uav_ncnn_model/` beside the
source. Copy that directory, not just one file:

```bash
sudo install -d -o aegis -g aegis /opt/aegis/models/yolo11n_uav_ncnn_model
sudo cp -a yolo11n_uav_ncnn_model/. \
  /opt/aegis/models/yolo11n_uav_ncnn_model/
```

The repository training tool can produce the same artifact:

```bash
python tools/vision/train_detector.py \
  --data data/datasets/prepared-uav/dataset.yaml \
  --epochs 100 --device cpu --name uav-yolo11n --export-ncnn
```

That writes `runs/vision/train/uav-yolo11n/weights/best_ncnn_model/`. The
`aegis-edge-pi5.service` unit uses the stable deployment path
`/opt/aegis/models/yolo11n_uav_ncnn_model`.

#### IMX296 global-shutter CSI nose camera

The IMX296 is a CSI camera on the Raspberry Pi 5 connector, not a UVC device.
A `mount_pitch_deg: 0.0` forward mount is required by the Bamako config; the
camera must not be tilted down or mounted looking through a propeller.

1. Verify the camera is detected by the Raspberry Pi camera stack:

   ```bash
   rpicam-hello --list-cameras
   rpicam-still -t 1000 -o /tmp/aegis-imx296.jpg
   ```

2. The edge daemon consumes an OpenCV/V4L2 source. Confirm the installed
   image exposes the IMX296 as `/dev/video0`:

   ```bash
   v4l2-ctl --list-devices
   v4l2-ctl -d /dev/video0 --list-formats-ext
   ```

   If the image exposes the sensor only through libcamera with no V4L2 node,
   configure a libcamera-to-V4L2 capture bridge and validate it before flight;
   do not arm with a camera that `aegis.edge` cannot open. The service fails
   closed if `/dev/video0` is not readable.

3. Verify the service camera parameter and the C2 metadata agree:

   - `interceptor_1` edge service: `/dev/video0`, 50 Hz control loop.
   - `configs/bamako-swarm.json` onboard camera: `mount_pitch_deg: 0.0`,
     camera rate 25 Hz, interceptor target system 3.

4. Keep the CSI ribbon away from ESC power leads and strain-relieve it at the
   camera and the Pi connector.

The `aegis-edge-pi5.service` unit runs 50 Hz, `nav_gain 4.5`, `max_speed 45.0`,
`max_vertical_speed 25.0`, target system 3.

### 4.4 `interceptor_2` - ESP32-S3-DevKitC-1

`interceptor_2` is the interceptor in ground-guided C2-only mode. Its config has
`handoff_range_m: 0.0` and no onboard camera entry. Do not install
`aegis.edge` on this board: there is no local terminal handoff, no camera seeker,
and no visual PN loop. C2 remains in `MID_COURSE` lead guidance to the
engagement envelope.

#### Power and UART wiring

- Power the ESP32-S3 from a dedicated 5 V / 1 A UBEC through a 1 A fuse. The
  ESP32-S3 is 3.3 V logic; its 5 V input is only the board/regulator input.
- Use UART1 on the DevKitC-1, wired as **GPIO 17 TX / GPIO 18 RX** (the
  PX4 TELEM2 TX/RX crossover below):

| PX4 TELEM2 | ESP32-S3 DevKitC-1 |
|---|---|
| pin 2 TX (3.3 V) | GPIO18, UART1 RX |
| pin 3 RX (3.3 V) | GPIO17, UART1 TX |
| pin 6 GND | GND |
| pin 1 VCC | not connected |

- Configure UART1 at 921600 baud, 8N1, no flow control. Do not connect 5 V
  signals to GPIO17/18.
- Mount the 2.4 GHz antenna clear of the ELRS receiver antenna, GPS, and
  carbon fiber; verify the RF link before any flight.

#### Wi-Fi/ESP-NOW UDP MAVLink bridge (port 14543)

The ESP32-S3 is a transparent serial-to-UDP MAVLink bridge:

- UART side: PX4 `TELEM2` at 921600 baud.
- UDP side: **port 14543**, matching the `interceptor_2` connection in
  `configs/bamako-swarm.json` (`udpin:0.0.0.0:14543` on the C2 host).
- Wi-Fi mode: configure a static station IP and the C2 host address; bind the
  local UDP port to 14543 and send MAVLink frames to `C2_IP:14543`. Permit UDP
  14543 through the C2 host firewall. Only one `interceptor_2` bridge may use
  that port on a given subnet.
- ESP-NOW mode: use a ground-side ESP32/ESP32-S3 gateway that terminates the
  ESP-NOW peer link and exposes UDP 14543 to the C2 host. Set the same Wi-Fi
  channel on both ends and verify the peer MAC address. ESP-NOW is a link-layer
  replacement for Wi-Fi, not a second UDP port.
- The bridge must be transparent to MAVLink bytes. Do not parse or synthesize
  flight commands in the bridge. PX4 heartbeats and `AUTO.LOITER` remain
  authoritative on the UART side.
- Add a watchdog so that loss of the C2 UDP peer or Wi-Fi link does not leave a
  stale half-open socket. PX4's own RC/offboard failsafes remain the final
  authority.

There is no systemd unit for this vehicle: the ESP32-S3 runs firmware, not
Linux. Flash the bridge firmware, verify UART loopback and UDP connectivity,
and record the firmware version in the vehicle log. Keep the antenna and
power wiring fixed so the Wi-Fi/ESP-NOW channel cannot be changed accidentally.

## 5. Companion software installation

Use the same layout on `sentinel_1`, both UNO Q boards, and the Pi 5:

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin aegis
sudo usermod -aG dialout,video aegis
sudo install -d -o aegis -g aegis /opt/aegis/app /opt/aegis/models

# Clone or copy the Aegis checkout to /opt/aegis/app.
sudo -u aegis git clone <repository-url> /opt/aegis/app
sudo -u aegis /usr/bin/python3 -m venv /opt/aegis/venv
sudo -u aegis /opt/aegis/venv/bin/python -m pip install --upgrade pip
sudo -u aegis /opt/aegis/venv/bin/python -m pip install \
  '/opt/aegis/app[mavlink,perception]'
```

On the Pi 5, also install NCNN runtime support:

```bash
sudo -u aegis /opt/aegis/venv/bin/python -m pip install ncnn
```

On the Jetson, do not let plain `pip install` replace NVIDIA's CUDA-enabled
PyTorch with a desktop/CPU wheel. Use the JetPack-compatible wheels and verify
`python -c "import torch; print(torch.cuda.is_available())"` before exporting
the TensorRT engine.

The deployment paths used by the services are:

| Path | Contents |
|---|---|
| `/opt/aegis/app` | Aegis checkout |
| `/opt/aegis/venv` | Python virtual environment |
| `/opt/aegis/models/yolo11n_uav.engine` | Jetson FP16 TensorRT engine |
| `/opt/aegis/models/yolo11n_uav_ncnn_model/` | Pi 5 NCNN model directory |
| `/opt/aegis/models/yolo11n_uav.onnx` | Portable ONNX / UNO Q model |
| `/etc/aegis/edge-pi5.env` | Optional Pi 5 overrides (must not enable unsafe flight) |
| `/etc/aegis/edge-unoq.env` | Optional UNO Q overrides (must not enable unsafe flight) |

## 6. systemd Autostart Services

The repository ships two systemd autostart services:

| Unit | Installed on | Target | UART | Loop | Nav gain | Max speed |
|---|---|---|---:|---:|---:|---:|
| [`aegis-edge-pi5.service`](../deploy/systemd/aegis-edge-pi5.service) | `interceptor_1` | 3 | `/dev/ttyAMA0:921600` | 50 Hz | 4.5 | 45.0 m/s |
| [`aegis-edge-unoq.service`](../deploy/systemd/aegis-edge-unoq.service) | `interceptor_3` | 5 | `/dev/ttyHS1:921600` | 25 Hz | 4.2 | 42.0 m/s |

Install only the matching unit on the matching interceptor board:

```bash
sudo install -m 0644 deploy/systemd/aegis-edge-pi5.service \
  /etc/systemd/system/aegis-edge-pi5.service
sudo systemd-analyze verify /etc/systemd/system/aegis-edge-pi5.service
sudo systemctl daemon-reload
sudo systemctl enable --now aegis-edge-pi5.service
```

```bash
sudo install -m 0644 deploy/systemd/aegis-edge-unoq.service \
  /etc/systemd/system/aegis-edge-unoq.service
sudo systemd-analyze verify /etc/systemd/system/aegis-edge-unoq.service
sudo systemctl daemon-reload
sudo systemctl enable --now aegis-edge-unoq.service
```

The units run as the unprivileged `aegis` user with `dialout` and `video`
supplementary groups. They set `AEGIS_ALLOW_UNSAFE_FLIGHT` to be unset and
refuse to start if an environment file injects it. They also start only when
their serial device exists and stop cleanly with `SIGINT` so the edge daemon
can leave PX4 in a safe mode.

Useful checks:

```bash
systemctl status aegis-edge-pi5.service
journalctl -u aegis-edge-pi5.service -f
systemctl show -p FragmentPath -p UnsetEnvironment aegis-edge-pi5.service
```

After the service is running, PX4 should see the companion heartbeat and the
C2 console should see the vehicle. The daemon must not request OFFBOARD from a
standing start; it only requests it when a valid C2 terminal cue is received.
A pilot override, lost telemetry/heartbeat, camera loss, or deadman expiry must
stop velocity streaming and leave/hold the vehicle safely.

### 6.1 Why only two systemd units?

`aegis.edge` is terminal-guidance software for an interceptor with a local
camera and visual PN. It is not the sentinel detector, the ESP32 serial/Wi-Fi
bridge, or a flight-controller firmware service. Therefore:

- `sentinel_1` and `sentinel_2` do not run `aegis.edge`; their camera/gimbal
  integration is provisioned by the sentinel camera stack or the site C2
  service, and must not be given terminal-handoff authority accidentally.
- `interceptor_2` has `handoff_range_m: 0.0` and no onboard camera by design;
  it has no edge unit.
- the ESP32-S3 uses flashed firmware, not systemd.

The two `.service` files in `deploy/systemd/` are the complete Aegis-owned
systemd surface for this fleet. Do not copy the Pi 5 unit onto an UNO Q or the
UNO Q unit onto a sentinel.

## 7. Mandatory Bench Safety Checklist

### 7.1 Props-off bench test

Complete this in order with **all propellers removed**:

- [ ] Restrain the airframe; remove props; confirm no loose tools in the
      propeller arcs.
- [ ] Power only the companion board from a current-limited supply or
      smoke-stopper. Measure 19.0 V / 5.1 V / 5.0 V as appropriate before
      connecting the board.
- [ ] Verify common ground, TX/RX crossover, and no connection to TELEM2 VCC.
- [ ] Boot the companion; confirm the right `/dev/tty*` node exists and the
      configured service can open it.
- [ ] Confirm the camera is detected and the expected model artifact loads.
- [ ] Start the edge daemon in the foreground. It must show a fresh companion
      heartbeat and must not command OFFBOARD until a C2 cue arrives.
- [ ] Send a valid C2 terminal cue only from a test session. Confirm the edge
      enters OFFBOARD/velocity streaming and the expected telemetry is visible.
- [ ] Stop the cue or remove the cue source. Confirm the deadman expires,
      velocity streaming stops, and PX4 moves to a safe hold/loiter state.
- [ ] Confirm a **fresh** cue is required after the deadman; no automatic
      resume is acceptable.
- [ ] Verify the systemd unit's `UnsetEnvironment` and environment files do not
      contain `AEGIS_ALLOW_UNSAFE_FLIGHT`.
- [ ] Shut down, disconnect the battery, and record the result in the site
      log. A failed item blocks the flight.

Do not use a powered flight battery for a first board bring-up. Do not perform
a motor-spin test with the props removed merely to "save time" in place of
the checklist above.

## 8. ExpressLRS safety-pilot override verification

Even with Aegis engaged, the ExpressLRS RC link must be able to take control.
The mandatory failsafe setting is `COM_OBL_RC_ACT = Position mode`. The
required PX4 settings are:

| Parameter | Value | Meaning |
|---|---|---|
| `COM_OBL_RC_ACT` | `Position mode` (`0`) | If offboard control is lost while RC is present, return to Position mode rather than continuing offboard |
| `COM_RC_OVERRIDE` | `3` | Bit 0 enables stick override in auto modes; bit 1 enables stick override in offboard |
| `COM_RC_STICK_OV` | verify the configured value (default about 30%) | Percentage stick deflection that triggers takeover |

Procedure, props removed:

1. Bind the ExpressLRS receiver to the transmitter. Verify model match, link
   quality, and failsafe settings. Set the receiver failsafe to a safe no-pulse
   behavior for PX4; do not leave it holding a stale high-throttle command.
2. In QGroundControl or the PX4 console, verify the RC inputs respond, the
   flight-mode switch maps as intended, and the arm/disarm switch is
   unambiguous.
3. Run the Aegis bench session and confirm the edge can enter OFFBOARD only
   after an approved terminal cue.
4. Move the RC sticks beyond `COM_RC_STICK_OV`. PX4 must switch to Position
   mode immediately. Confirm the edge daemon logs that the safety pilot left
   OFFBOARD, latches the override, and stops streaming velocity setpoints.
5. Center the sticks, take the vehicle back to a safe mode, and verify that a
   fresh C2 cue is required before Aegis can request OFFBOARD again.
6. Verify RC link loss and receiver failsafe separately with the vehicle
   restrained and props removed. Confirm PX4 follows its configured RC-loss
   failsafe and does not resume an old Aegis engagement.

Record the RC override result and receiver firmware version before flight.
`COM_OBL_RC_ACT` protects the offboard-loss path; `COM_RC_OVERRIDE` enables
the pilot's stick takeover in OFFBOARD. Both are mandatory checks.

## 9. ANAC Mali Regulatory/Airspace Pre-Flight Checklist

This is an operations checklist, not legal advice. Confirm the current
requirements with **ANAC Mali**, ASECNA/AIP Mali, and the site security
authorities before every flight. Mali's civil aviation framework was amended
by Loi n°2025-008 du 22 mai 2025; verify the current implementing texts and
UAS requirements before assuming an earlier rule still applies.

- [ ] Operator/entity registration and UAS registration with ANAC Mali are
      current; the aircraft and serial numbers match the flight log.
- [ ] Remote-pilot license/qualification is current for the operation.
      Record the pilot in command and safety pilot separately.
- [ ] Liability insurance is active and covers the site, operation type,
      and any external payload.
- [ ] Site/operator permission is documented. The Bamako test range is not
      automatically open to all UAS operations.
- [ ] Airspace coordination is complete: Bamako Modibo Keita (BKO) airport
      CTR/TMA, ASECNA AIP, NOTAMs, airport authority, and any military or
      government restrictions. Do not operate near BKO or restricted airspace
      without explicit clearance.
- [ ] Flight authorization/notification covers the planned area,
      altitude, times, VLOS/BVLOS conditions, and maximum number of aircraft.
- [ ] The software geofence (150 m protected core, 150-800 m engagement ring,
      +/-1000 m operating volume, configured altitude bounds) is only a
      containment aid. It is not legal permission and does not override a
      lower ANAC/ASECNA altitude or area restriction.
- [ ] Frequency use is authorized: ELRS 2.4 GHz, Wi-Fi/ESP-NOW, and any
      telemetry links are within the permitted spectrum rules. Any physical
      RF jammer or countermeasure payload is separately authorized and safed
      for this flight; Aegis itself never actuates it.
- [ ] Weather and site conditions are within the operation envelope:
      visibility, wind, precipitation, lightning, GNSS, and RF interference.
- [ ] People/crowd control, emergency services access, fire extinguisher,
      first-aid kit, and a flight-termination plan are in place.
- [ ] Public-safety/security coordination is complete for the Bamako site.
      Carry the authorization documents and incident-reporting contact.
- [ ] Flight log, serial numbers, battery records, firmware versions, and
      maintenance status are recorded. Report any occurrence as required by
      ANAC Mali.
- [ ] Confirm the site survey and origin `12.6392, -8.0029, 340.0 m AMSL`
      match the actual launch point before applying the ENU configuration.

## 10. Quick acceptance matrix

| Check | sentinel_1 | sentinel_2 | interceptor_1 | interceptor_2 | interceptor_3 |
|---|---|---|---|---|---|
| Props removed for bench | required | required | required | required | required |
| TELEM2 921600 / 3.3 V | yes | yes | yes | yes | yes |
| Companion UART | `/dev/ttyTHS1` | `/dev/ttyHS1` | `/dev/ttyAMA0` | UART1 GPIO17/18 | `/dev/ttyHS1` |
| BEC | 19 V / 4 A | 5.1 V / 3 A | 5.1 V / 5 A | 5 V / 1 A | 5.1 V / 3 A |
| Edge systemd | none | none | `aegis-edge-pi5.service` | none | `aegis-edge-unoq.service` |
| Camera | EO/IR 25 Hz, pitch -30.0 | UVC 12 Hz, pitch -30.0 | IMX296 CSI, pitch 0.0 | none | UVC 12 Hz, pitch 0.0 |
| Model artifact | TensorRT FP16 `.engine` | portable ONNX | NCNN directory | n/a | portable ONNX |
| Terminal handoff | none | none | 100 m | `0.0` (C2 only) | 75 m |
| RC override verified | required | required | required | required | required |
| ANAC Mali sign-off | required | required | required | required | required |

## 11. References

- PX4 MAVLink peripherals and TELEM2 setup:
  <https://docs.px4.io/main/en/peripherals/mavlink_peripherals.html>
- PX4 parameters (`MAV_*`, `SER_TEL2_BAUD`, `COM_OBL_RC_ACT`,
  `COM_RC_OVERRIDE`):
  <https://docs.px4.io/main/en/advanced_config/parameter_reference.html>
- PX4 companion-computer serial wiring:
  <https://docs.px4.io/main/en/companion_computer/pixhawk_companion.html>
- PX4 offboard mode and RC override:
  <https://docs.px4.io/main/en/flight_modes/offboard.html>
- Arduino UNO Q Linux/STM32 Bridge UART and `arduino-router` warning:
  <https://docs.arduino.cc/software/app-lab/bridge/bridge-api/>
- Arduino UNO Q datasheet and JCTL 1.8 V debug connector:
  <https://docs.arduino.cc/resources/datasheets/ABX00162-ABX00173-datasheet.pdf>
- ANAC Mali: <https://anacmali.org/>
- Aegis vision export workflow: [`tools/vision/README.md`](../tools/vision/README.md)
- Aegis edge deployment examples: [`configs/edge-bullet.json`](../configs/edge-bullet.json)
  and [`configs/README.md`](../configs/README.md)
