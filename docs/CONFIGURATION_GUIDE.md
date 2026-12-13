# Teton Device: step-by-step configuration guide

This is a technician-facing walkthrough of the provisioning flow,
captured on real hardware (an ASUS VivoBook running Ubuntu 26.04 LTS,
Wi-Fi interface `wlo1`) rather than the simulated demo. Screenshots are
of the actual SSH session used to drive the device during this run.

## Chapter 1: First-time setup and provisioning

### Step 0: Install dependencies

```bash
./scripts/setup.sh
```

![Setup complete](images/01-setup-complete.jpg)

This installs `python3`, `python3-pip`, `nodejs`, `npm`,
`network-manager`, and everything in `requirements.txt`. See
`README.md` if you are on a non-Ubuntu/Debian machine, this script
only supports `apt`-based systems.

### Step 1: Start the device

```bash
cd device
sudo TETON_SIMULATE=0 TETON_WIFI_INTERFACE=wlo1 python3 app.py
```

Replace `wlo1` with your own Wi-Fi interface name (`nmcli device
status`, look for `TYPE wifi`). This must run as root: `nmcli` needs
it for the access point, and so does binding port 80 for the
captive-portal listener.

The device brings up a temporary access point and prints a QR code,
a setup PIN, and a short verification key:

![Device started, QR code shown](images/02-startup-qr.jpg)

- Scanning the QR code (or joining the printed network by hand) should
  trigger the phone's own "Sign in to network" prompt.
- The verification key is read back to confirm the phone actually
  reached this device, not an impostor access point with the same
  name.
- The PIN is never sent over the air unencrypted, it authorizes the
  one person physically standing at the device.
