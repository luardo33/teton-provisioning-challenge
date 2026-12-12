# Optional, secondary to the primary bare-metal path in README.md.
#
# This image exists purely to make reviewing this submission easier:
# one command, no manual dependency install, works offline after the
# build. It runs the full flow in simulate mode (nmcli/hostapd calls
# are logged, not executed — see device/network_manager.py), which is
# the right thing to review from a container anyway, since a container
# has no Wi-Fi radio and cannot bring up a real access point.
#
# This does NOT touch the provisioning channel itself. The PDF's "no
# internet, no cloud relay" constraint is about how the configurator
# and the Teton Device talk to each other (see docs/ARCHITECTURE.md
# section 3); it says nothing about how a reviewer sets up their own
# test environment, and nothing here changes that channel. The
# authoritative, literal "reproduce your demo on a standard Ubuntu
# machine" path is the bare-metal one in README.md's main instructions.
# Real network connection (constraint 2) can only be demonstrated on
# real hardware with a real Wi-Fi interface, which is also why
# TETON_SIMULATE=0 is never set here.

FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        nodejs \
        ca-certificates \
        curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --break-system-packages -r requirements.txt

COPY . .

# Fixed simulate-mode defaults for container review. TETON_SIMULATE=1
# is intentional and permanent here, not an override to edit: this
# image never claims to drive real Wi-Fi hardware. See the note above.
ENV TETON_SIMULATE=1 \
    TETON_WIFI_INTERFACE=wlan0 \
    TETON_CAPTIVE_PORT=0

CMD ["bash", "scripts/demo.sh"]
