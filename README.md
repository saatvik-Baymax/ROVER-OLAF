# Rover Mission Control

A Raspberry Pi 4 rover with a Pi Camera and 4WD (TB6612FNG driver). It streams live video to a space-themed web dashboard. You can drive it from the dashboard or a **USB gamepad**, or switch on **Follow target** and it drives up to a red card by itself, stopping in front of it.

| File | What it is |
|---|---|
| `rover.py` | The program that runs on the Pi: camera, motors, target detection, web server |
| `index.html` | The dashboard. The Pi serves it, and GitHub Pages shows it as a demo |
| `rover.service` | Starts the rover automatically when the Pi boots |

---

## 1. Put the files on the Pi

On your laptop (Command Prompt), with the files in `D:\PROJECTS\rover\rover-github`:

```
scp -r D:\PROJECTS\rover\rover-github saatvik@rover.local:~/rover
```

On the Pi (SSH or monitor), once:

```
sudo apt install -y python3-evdev
```

Then every time:

```
cd ~/rover
python3 rover.py
```

**Updating files later:** `~/rover` already exists, so copy just the files:

```
scp D:\PROJECTS\rover\rover-github\* saatvik@rover.local:~/rover/
```

Open the dashboard at `http://<pi-address>:8000`. On the Rover Wi-Fi (section 5) that is **http://10.42.0.1:8000**.

> The old `drive.py` is replaced by `rover.py`. Don't run both at once, because only one program can use the camera.

---

## 2. Gamepad (Redgear with USB dongle)

Plug the dongle into any USB port on the Pi and switch the pad on. If it has an **ANALOG / MODE** button, press it so the analog light is on, otherwise the sticks may not work. When the program starts it prints `Gamepad connected: ...` and the dashboard shows **PAD ON**.

| Gamepad | Does |
|---|---|
| Left stick or D-pad | Drive (stick: push further = faster) |
| START | Follow target on/off |
| B | Stop |
| LB / RB | Speed −10% / +10% |
| Y (or X) | Learn colour (card in the middle of the picture) |

- The gamepad works **without the laptop**. Once the rover is on, you can drive and start follow mode from the pad alone.
- Moving the stick during follow mode takes over (manual). Press START again to resume following.
- Unplugging the dongle or turning the pad off stops the rover.
- **Different buttons?** Every press is printed in the SSH window or log (e.g. `Gamepad button: BTN_EAST`). Send me those names and I can re-map them in the `Gamepad` class in `rover.py`.

---

## 3. Follow mode: how it works and how to use it

- The rover looks for the **biggest red, roughly square blob**: your card's red border plus its dots.
- **Card left of centre** → it turns left. **Right of centre** → it turns right.
- **Closer = bigger.** When the card fills the "Stop when card fills" amount of the picture (default 45%, about 30 cm for a 10 cm card), it stops.
- It **stops** if the card is lost, if you press STOP or Space, or if the dashboard disconnects for 1.5 s.
- **Search when lost** (optional) makes it spin slowly to look for the card.

**Every time you set up somewhere new:**
1. Hold the card in the **middle** of the picture, about 30 cm away.
2. Press **Learn colour**. It learns the card's red in that room's lighting.
3. Press **Show mask** to check: the card should be white and everything else black.

**Tips:**
- **Make the red bold.** A thicker border (1–1.5 cm) or a filled red square is seen from much further away: about 2.5 m instead of about 1.5 m.
- Keep other **red things out of view**: shirts, bags, red chairs.
- Good, even light helps. Avoid strong sunlight behind the card.

Settings (learned colour, stop size, speed, turn power) are saved in `settings.json` and survive restarts.

---

## 4. Connect the Pi to your phone hotspot (monitor + keyboard)

1. On the phone, turn on the hotspot. If there's a band option, choose **2.4 GHz** (iPhone: turn on *Maximise Compatibility*).
2. Plug the monitor and keyboard into the Pi, log in, and open a terminal.
3. Run:

```
nmcli device wifi list
sudo nmcli device wifi connect "YOUR_HOTSPOT_NAME" password "YOUR_HOTSPOT_PASSWORD"
sudo nmcli connection modify "YOUR_HOTSPOT_NAME" connection.autoconnect-priority 20
hostname -I
```

The last line shows the Pi's address, e.g. `192.168.43.57`. Connect the laptop to the same hotspot and open `http://192.168.43.57:8000`.

The Pi remembers home Wi-Fi too. With the higher priority it picks the hotspot when both are around.

---

## 5. Rover Wi-Fi: no router needed (recommended for presentations)

The Pi creates its own network called **Rover**. Your laptop or phone joins it directly, with no venue Wi-Fi or internet involved.

Do this with the **monitor and keyboard** connected, because it disconnects SSH:

```
sudo nmcli connection add type wifi ifname wlan0 con-name RoverAP autoconnect yes ssid Rover \
  802-11-wireless.mode ap 802-11-wireless.band bg ipv4.method shared \
  wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp \
  wifi-sec.psk "rover1234" connection.autoconnect-priority 50
sudo nmcli connection up RoverAP
```

- Network name: **Rover**, password: **rover1234**. Change them in the command if you like (the password needs at least 8 characters).
- The Pi's address on this network is always **10.42.0.1**.
- SSH: `ssh saatvik@10.42.0.1`
- The laptop has **no internet** while connected to Rover. That's normal.

**Switch back to internet (phone hotspot / home Wi-Fi):**

```
sudo nmcli connection up "YOUR_HOTSPOT_NAME"
```

That lasts until the next reboot. To stop Rover Wi-Fi from starting at boot:

```
sudo nmcli connection modify RoverAP connection.autoconnect no
```

To turn it back on: `sudo nmcli connection modify RoverAP connection.autoconnect yes`

---

## 6. Start automatically when the rover is switched on

```
cd ~/rover
sudo cp rover.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rover
```

- Live log: `journalctl -u rover -f`
- Stop it (e.g. to run `python3 rover.py` yourself): `sudo systemctl stop rover`
- Restart after changing files: `sudo systemctl restart rover`
- Turn autostart off: `sudo systemctl disable rover`

If your username isn't `saatvik`, change the three `saatvik` paths in `rover.service` first.

---

## 7. Host the dashboard on GitHub Pages

1. On github.com, create a new repository, e.g. `rover`.
2. **Add file → Upload files**, drag in `index.html`, `rover.py`, `rover.service` and `README.md`, then commit.
3. Go to **Settings → Pages**. Under *Build and deployment*, choose **Deploy from a branch**, branch **main**, folder **/(root)**, then **Save**.
4. After about a minute the site is live at `https://<your-username>.github.io/rover/`.
5. Optional: in `index.html`, change the footer link `href="https://github.com/"` to your repo's address.

**Why the GitHub page can't drive the rover:** browsers block an https website from talking to a device on your local network over plain http. The GitHub page runs in **demo mode** with a simulated target, and it tells visitors how to reach the real rover. You always drive from the copy the Pi serves.

---

## 8. Presentation checklist

1. At home: set up Rover Wi-Fi (section 5) and autostart (section 6). Test once.
2. At the venue: switch the battery on and plug in the power bank. Wait about 1 minute.
3. Connect the laptop or phone to the **Rover** Wi-Fi.
4. Open **http://10.42.0.1:8000**.
5. Hold the card about 30 cm in front of the camera and press **Learn colour**. Check **Show mask**.
6. Put the card 1–2 m in front of the rover and press **Follow target** (the **F** key, or **START** on the gamepad).
7. Keep a finger on **Space** or the gamepad's **B** (stop), just in case.

**Backup if the laptop won't connect:** the same page works on a phone, and the **gamepad works with no laptop or Wi-Fi at all**.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Page won't load | Check you're on the same network. Open `http://<ip>:8000`, not `rover.local` |
| `Device or resource busy` / camera error | Another program is using the camera: `sudo systemctl stop rover`, or close drive.py |
| One side's wheels go the wrong way | In `rover.py` flip `LEFT_INVERT` or `RIGHT_INVERT` (True ↔ False) for that side |
| Up/Down turn the rover, Left/Right drive it | Left and right are on the other channels: change `LEFT_ON_CHANNEL` ("A" ↔ "B") |
| Gamepad not detected | Run `sudo apt install -y python3-evdev`, re-plug the dongle, press the pad's home/power button, restart rover.py |
| Gamepad stick does nothing but buttons work | Press the pad's ANALOG/MODE button |
| Picture upside down | `FLIP_IMAGE` in `rover.py` |
| Follow ignores the card | Press **Learn colour** with the card centred. Check **Show mask** |
| Follow chases something else | Remove red objects from view, or learn the colour again |
| It stops too far or too close | Change **Stop when card fills** |
| It turns too weakly or overshoots | Change **Turn power** |

## Wiring (TB6612FNG → Pi)

| TB6612 | Pi |
|---|---|
| PWMA, AIN1, AIN2 | GPIO 12, 23, 24 (channel A, AO1/AO2) |
| PWMB, BIN1, BIN2 | GPIO 13, 5, 6 (channel B, BO1/BO2) |

On this rover the right wheels are on channel A and the left wheels on channel B. `LEFT_ON_CHANNEL`, `LEFT_INVERT` and `RIGHT_INVERT` in `rover.py` handle that in software, so there's no rewiring.
| STBY | GPIO 25 |
| VCC / GND | 3.3 V / GND (GND shared with the motor supply) |
| VM | 6 V from the XL6009 (2 × 18650) |
