#!/usr/bin/env bash
# Home Assistant OS in a KVM virtual machine on Luna's server (deploy/home-assistant/README.md).
#
# Run once as root, inside tmux, so a dropped SSH session does not stop it halfway:
#   sudo bash deploy/home-assistant/install-vm.sh
#
# What it does, in order, stopping at the first failure:
#   1. installs KVM, libvirt and virt-install (no desktop parts);
#   2. lets the server's user manage virtual machines (group libvirt);
#   3. puts the server's network port into a bridge br0 with the same MAC address, so the router still
#      gives the server 192.168.88.241. A timer rolls the network back by itself in 4 minutes unless the
#      bridge is checked and working, so a broken network repairs itself without anyone at the console;
#   4. keeps the Ollama port closed from the LAN on the bridge too (the old rule names enp+ only);
#   5. lets the bridge forward if Docker's firewall ever sees bridged traffic;
#   6. creates the virtual machine from the verified image and starts it with the server.
# Running it again skips the steps that are already done.
set -euo pipefail
# Tools answer in the server's language (Russian); the checks below read their English output.
export LC_ALL=C

USER_NAME="${SUDO_USER:-umarbek}"
PORT_NAME="enp3s0"
BRIDGE="br0"
HOST_IP="192.168.88.241"
ROUTER_IP="192.168.88.1"
VM_NAME="haos"
VM_RAM_MB=4096
VM_CPUS=2
IMAGE_SOURCE="/data/haos-download/haos_ova-18.4.qcow2"
# sha256 of the unpacked image; the .xz was checked against the release digest when it was downloaded
IMAGE_SHA256="ff79d816ab3db5aeb00668638c8e413c7db9121eb6fcec45880d598f41eddeb6"
IMAGE_TARGET="/var/lib/libvirt/images/${VM_NAME}.qcow2"
NETPLAN_FILE="/etc/netplan/60-${BRIDGE}.yaml"
ROLLBACK_SECONDS=240

say() { printf '\n== %s\n' "$*"; }
fail() { printf '\n!! %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run it with sudo"
command -v tmux >/dev/null && [ -n "${TMUX:-}" ] || echo "note: not inside tmux; a dropped SSH session will stop the script"

say "1. KVM, libvirt and virt-install"
if ! command -v virt-install >/dev/null || ! command -v qemu-img >/dev/null; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends \
    qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients virtinst ovmf
fi
systemctl enable --now libvirtd >/dev/null 2>&1 \
  || systemctl enable --now virtqemud.socket virtnetworkd.socket virtstoraged.socket
# The default NAT network is not used: the machine sits on the home LAN through the bridge.
if virsh net-info default >/dev/null 2>&1; then
  virsh net-autostart default --disable >/dev/null 2>&1 || true
  virsh net-destroy default >/dev/null 2>&1 || true
fi

say "2. $USER_NAME may manage virtual machines"
usermod -aG libvirt,kvm "$USER_NAME"

say "3. Bridge $BRIDGE on $PORT_NAME"
if ip -4 addr show "$BRIDGE" 2>/dev/null | grep -q "inet $HOST_IP/"; then
  echo "already in place"
else
  mac="$(cat "/sys/class/net/$PORT_NAME/address")"
  backup="/root/netplan-backup-$(date +%Y%m%d-%H%M%S)"
  cp -a /etc/netplan "$backup"
  echo "current network settings (backup in $backup):"
  netplan get
  cat > "$NETPLAN_FILE" <<EOF
# Home Assistant's virtual machine sits on the home LAN through this bridge (deploy/home-assistant).
# The bridge keeps the port's MAC address, so the router still hands out $HOST_IP.
network:
  version: 2
  renderer: NetworkManager
  ethernets:
    $PORT_NAME:
      dhcp4: false
      dhcp6: false
      accept-ra: false
      link-local: []
  bridges:
    $BRIDGE:
      interfaces: [$PORT_NAME]
      macaddress: "$mac"
      dhcp4: true
      dhcp-identifier: mac
      accept-ra: true
      parameters:
        stp: false
        forward-delay: 0
EOF
  chmod 600 "$NETPLAN_FILE"
  netplan generate
  addresses="$(netplan get "ethernets.$PORT_NAME.addresses" 2>/dev/null || true)"
  if [ -n "$addresses" ] && [ "$addresses" != "null" ]; then
    rm -f "$NETPLAN_FILE"
    fail "$PORT_NAME has fixed addresses in another netplan file; the bridge was not applied"
  fi
  cat > /root/netplan-rollback.sh <<EOF
#!/bin/sh
rm -f "$NETPLAN_FILE"
netplan apply
logger -t home-assistant-vm "bridge $BRIDGE rolled back"
EOF
  chmod 700 /root/netplan-rollback.sh
  systemctl stop netplan-rollback.timer >/dev/null 2>&1 || true
  systemctl reset-failed netplan-rollback.timer netplan-rollback.service >/dev/null 2>&1 || true
  systemd-run --quiet --unit=netplan-rollback --on-active="$ROLLBACK_SECONDS" /bin/sh /root/netplan-rollback.sh
  echo "applying; the network rolls back by itself in $ROLLBACK_SECONDS s unless the check below passes"
  netplan apply
  ok=0
  for _ in $(seq 1 45); do
    if ip -4 addr show "$BRIDGE" | grep -q "inet $HOST_IP/" && ping -c1 -W2 "$ROUTER_IP" >/dev/null 2>&1; then
      ok=1
      break
    fi
    sleep 2
  done
  if [ "$ok" -ne 1 ]; then
    echo "the bridge did not come up with $HOST_IP; rolling back now"
    systemctl stop netplan-rollback.timer >/dev/null 2>&1 || true
    /bin/sh /root/netplan-rollback.sh
    fail "network restored from $backup; nothing else was changed"
  fi
  systemctl stop netplan-rollback.timer
  echo "bridge is up: $(ip -4 -br addr show "$BRIDGE")"
fi

say "4. Ollama stays closed from the LAN on $BRIDGE"
if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw deny in on "$BRIDGE" to any port 11434 proto tcp >/dev/null
  ufw status | grep 11434 || true
fi

say "5. Docker's firewall lets the bridge forward"
cat > /etc/systemd/system/br0-docker-forward.service <<EOF
[Unit]
Description=Let bridged virtual machines through Docker's FORWARD policy
After=docker.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -n -L DOCKER-USER >/dev/null 2>&1 || exit 0; iptables -C DOCKER-USER -i $BRIDGE -o $BRIDGE -j ACCEPT 2>/dev/null || iptables -I DOCKER-USER -i $BRIDGE -o $BRIDGE -j ACCEPT'

[Install]
WantedBy=docker.service
EOF
systemctl daemon-reload
systemctl enable --now br0-docker-forward.service

say "6. Virtual machine $VM_NAME"
if virsh dominfo "$VM_NAME" >/dev/null 2>&1; then
  echo "already defined"
else
  [ -f "$IMAGE_SOURCE" ] || fail "image $IMAGE_SOURCE is missing"
  echo "$IMAGE_SHA256  $IMAGE_SOURCE" | sha256sum -c - || fail "image checksum does not match"
  install -m 0600 "$IMAGE_SOURCE" "$IMAGE_TARGET"  # libvirt hands it to its own user when the machine starts
  virt-install \
    --name "$VM_NAME" \
    --description "Home Assistant OS (deploy/home-assistant)" \
    --osinfo generic \
    --memory "$VM_RAM_MB" \
    --vcpus "$VM_CPUS" \
    --disk "$IMAGE_TARGET,bus=scsi" \
    --controller type=scsi,model=virtio-scsi \
    --network "bridge=$BRIDGE,model=virtio" \
    --channel unix,target.type=virtio,name=org.qemu.guest_agent.0 \
    --boot uefi,firmware.feature0.name=secure-boot,firmware.feature0.enabled=no \
    --graphics none \
    --import \
    --autostart \
    --noautoconsole
fi
virsh autostart "$VM_NAME" >/dev/null
virsh dominfo "$VM_NAME" | grep -E "State|Autostart|Max memory|CPU\(s\)"
echo "MAC address: $(virsh domiflist "$VM_NAME" | awk '/bridge/ {print $5}')"

say "Done"
echo "Home Assistant takes a few minutes on the first start. It is then at http://homeassistant.local:8123 for the"
echo "first setup and on port 80 after it,"
echo "or at the address the router gives the MAC above. HomeSec will report it as a new device."
