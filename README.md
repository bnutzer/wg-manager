# wg-manager

Manages a small WireGuard server and its clients. All data, including the
private keys of the clients, lives in one file, `wg-manager.json`. `wgX.conf`,
client configs and QR codes are generated from it at any time.

Needs Python 3.9+, `wg` ([wireguard-tools](https://www.wireguard.com/install/))
and [`qrencode`](https://fukuchi.org/works/qrencode/), no Python packages. Most
Linux distributions package both tools.

## Usage

```sh
./wg-manager.py init                          # asks for networks, endpoint, ...
./wg-manager.py create --name phone           # allocates addresses, keys and PSK
./wg-manager.py qr --name phone               # or: clientconfig --name phone
sudo wg-quick up ./wg0.conf                   # first start
sudo ./wg-manager.py apply                    # later: load changes without a restart
```

| Command        | Purpose                                                           |
|----------------|-------------------------------------------------------------------|
| `init`         | Set up a server. Every question is also available as an option    |
| `create`       | Add a client                                                      |
| `replace`      | New private key and PSK for a client, addresses stay the same     |
| `remove`       | Delete a client                                                   |
| `list`         | Show clients, their addresses and whether they have a PSK         |
| `clientconfig` | Show the client config, or write it to a file with `-o`           |
| `qr`           | Show the client config as QR code, or write a PNG with `-o`       |
| `generate`     | Regenerate `wgX.conf`                                             |
| `apply`        | Regenerate `wgX.conf` and load it into the running interface      |

`create`, `replace` and `remove` update `wgX.conf`, but a running interface
only changes with `apply`.

Files are kept in the current directory; use `--dir` or `$WG_MANAGER_DIR` for
another one, e.g. `/etc/wireguard`. Use one directory per interface.

## Running WireGuard

`wg-quick up` creates the network interface from `wgX.conf`, sets its addresses
and routes, and runs hooks like `PostUp`; `wg-quick down` removes it again. This
is needed only once: afterwards `apply` loads added, replaced and removed
clients without interrupting the others. Only changes to the server's own
addresses or `extra` lines need a `down` and `up`.

To start the interface at boot, have your init system run `wg-quick up`. On
systems with systemd, wireguard-tools usually comes with a unit for this. It
expects the config in `/etc/wireguard`, so keep the files there
(`--dir /etc/wireguard`):

```sh
sudo wg-quick down ./wg0.conf                 # only if started by hand before
sudo systemctl enable --now wg-quick@wg0      # start now and at every boot
```

Other init systems, such as OpenRC on Alpine, need their own service for it; see
the documentation of your distribution.

To check the state, run `sudo wg show`. It lists each client as a peer, without
its name; compare "allowed ips" with the addresses from `./wg-manager.py list`.
A recent "latest handshake" means that the client has connected. If there is
none, it has not tried yet, its keys do not match, or a firewall blocks the UDP
port of the server.

## Editing wg-manager.json

The file may be edited by hand; run `apply` or `generate` afterwards. The
previous version is kept as `wg-manager.json.bak` by each command that changes it.

- `client_defaults` applies to all clients (`allowed_ips`, `dns`,
  `persistent_keepalive`). The clients need their new config afterwards.
- Each of these settings can be overridden by adding it to an entry in
  `clients`. An empty value counts too: `"dns": []` means no DNS server for
  this client, whatever the default is. Without the entry, the default applies.
  `create` sets them with `--allowed-ips`, `--dns` and `--persistent-keepalive`.
- `extra` is a list of additional lines for the `[Interface]` section, e.g.
  `["PostUp = some command"]`. It works for `server`, for an entry in `clients`,
  and in `client_defaults`. Hooks like `PostUp` are meant for clients using
  `wg-quick`; the WireGuard apps for phones do not support them.
- An existing setup can be carried over by entering the private keys and
  addresses. `"preshared_key": null` is a client without PSK, which `replace`
  can upgrade later.

## Routing all traffic through the server

By default clients send all their traffic through the tunnel. That needs
forwarding and NAT on the server, which wg-manager does not set up by itself.
With nftables and `eth0` as the public interface, for example:

```json
"extra": [
  "PostUp = sysctl -w net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1",
  "PostUp = nft 'add table inet %i; add chain inet %i nat { type nat hook postrouting priority srcnat; }; add rule inet %i nat oifname eth0 masquerade'",
  "PostDown = nft delete table inet %i"
]
```

Note that enabling IPv6 forwarding makes Linux ignore router advertisements
unless `net.ipv6.conf.eth0.accept_ra=2` is set. A server that gets its IPv6
default route that way would lose it.

## Why not an existing tool?

The goals were: a handful of clients, one central file, client configs and QR
codes that can be shown again at any time, and IPv6 inside the tunnel. That the
server knows the private keys of its clients is a deliberate trade-off for this.
As of December 2026, judging by documentation and, for the first two, source code:

- [wg-gen](https://github.com/mosquito/wg-gen) 0.2.2 (SQLite) does not store
  client private keys, so a config is only shown once, on creation.
- [wg-helper-script](https://github.com/xobotyi/wg-helper-script) 0.1.0 (YAML)
  is closest in design, but supports only one address per peer, so no dual stack.
- [wgpl](https://github.com/aleaz/wgpl) 1.2.0 (SQLite) is IPv4 only.
- [dsnet](https://github.com/naggie/dsnet) (Go, JSON) is the most mature one, but
  never stores client private keys by design.

## Tests

`python3 -m unittest`
