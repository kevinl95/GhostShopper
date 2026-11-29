# GhostShopper

Amazon shut off Dash buttons in 2019. The hardware still wakes up and joins Wi-Fi when you press it, and GhostShopper listens for that on your home network. A press becomes a price-per-unit lookup on [PriceCrow](https://pricecrow.com), a filtered pick of the best-value listing, and a push notification with a link to it on Amazon. You buy it yourself, then tap **Bought it** or **Skip**.

An entry for Kiroween's Resurrection category.

```
 Dash button ──ARP/DHCP──▶ Raspberry Pi                          AWS
                           ├─ listener (scapy)                    AgentCore Runtime: Buyer
                           └─ agent service ──invoke (IAM)──────▶ (Nova Act + AgentCore Browser)
                              rules, filters, SQLite,                   │ one results page
                              status page                               ▼
                                  │  ▲                            pricecrow.com
                       publish    │  │ outbound JSON stream
                                  ▼  │
                              ntfy server ◀── Bought it / Skip ── your phone ── Open ──▶ Amazon
                                                                                (you buy)
```

- Nova Act reads PriceCrow's page. Your filter rules, in plain Python, choose the pick.
- You make every purchase. GhostShopper never automates amazon.com: it sends you a link, and you open it and decide.
- GhostShopper holds no Amazon login, cookie, or card.
- Nothing on your network accepts inbound connections. Replies arrive over an outbound ntfy stream.
- It identifies itself as an agent on every website request. See [Agent identification and why GhostShopper does not automate Amazon](#agent-identification-and-why-ghostshopper-does-not-automate-amazon).

## Contents

- [Hardware setup](#hardware-setup)
- [Block the buttons from the internet](#block-the-buttons-from-the-internet)
- [ntfy setup](#ntfy-setup)
- [AWS setup](#aws-setup)
- [Pi setup](#pi-setup)
- [Configuration and filter rules](#configuration-and-filter-rules)
- [Environment variables](#environment-variables)
- [Using it](#using-it)
- [Agent identification and why GhostShopper does not automate Amazon](#agent-identification-and-why-ghostshopper-does-not-automate-amazon)
- [Security notes and known risks](#security-notes-and-known-risks)
- [Development](#development)

## Hardware setup

You need:

- A Raspberry Pi with networking: Raspberry Pi 3 B, 3 B+, 4, 5, or Zero 2 W, with a 64-bit Raspberry Pi OS (the image below is built from Raspberry Pi OS Lite arm64). The Pi only runs the listener and the agent service. The browser that reads PriceCrow runs in AWS, so a small Pi is enough; 1 GB of RAM is plenty. Use a proper 5 V 2.5 A (Pi 3) or better supply.
- One or more Dash buttons. A button that sat in its box for years can have a flat battery (one AAA lithium cell inside the case). If the LED does not light at all, that is the likely cause.
- A 2.4 GHz Wi-Fi network with WPA2 that you control, and a router where you can add firewall rules. Dash buttons cannot join 5 GHz-only or WPA3-only networks.
- A laptop or desktop with Wi-Fi for button setup. Linux is tested (Fedora 44).

**Network placement.** Put the Pi on the same local network segment (the same Wi-Fi or a bridged Ethernet LAN) as the buttons. The listener detects a press from the broadcast ARP probe and DHCP Request a button sends when it wakes, and broadcasts do not cross routers or separate VLANs. A guest network with client isolation hides them too. On most home routers the Ethernet ports and the main Wi-Fi are one network, so the Pi can use either.

**Put a button on Wi-Fi with `undash setup`.** This replaces the retired Amazon app. Run it from your laptop:

1. Install the CLI once, from a clone of this repository:

   ```
   python3 -m venv .venv
   .venv/bin/pip install -e ".[pi]"
   ```

   `undash` is then at `.venv/bin/undash`. Run `source .venv/bin/activate` if you want to type plain `undash`.

2. Hold the button for about 6 seconds until the LED pulses blue, then let go. A short press does not start setup: it blinks white, then red, because the button has no Wi-Fi saved yet. While the LED pulses blue, the button runs an open access point named **Amazon ConfigureMe**.
3. Join that network. Laptops cache Wi-Fi scans, so if it does not show up, rescan (on Linux: `nmcli dev wifi rescan`, then `nmcli dev wifi list | grep -i amazon`).

   ![GNOME Wi-Fi settings showing Amazon ConfigureMe as Connected](docs/images/wifi-configureme.png)
4. Run this soon after joining, because setup mode times out after a few minutes (hold the button for 6 seconds again if it does):

   ```
   .venv/bin/undash setup --ssid "YourWiFi"
   ```

   It asks for the Wi-Fi password (or reads it from stdin with `--password-stdin`). It reads the button's Device Info page at `http://192.168.0.1/`, sends the Wi-Fi settings, and prints the serial number, MAC address (in the `aa:bb:cc:dd:ee:ff` form the config uses), firmware version, and battery level. The password is not written to any file or log.

5. Rejoin your normal network. Add the printed MAC to `config.yaml`, and to the router block rule below.

After setup, a normal press blinks white and then usually red. Red is expected: the button joins your Wi-Fi, then fails to reach Amazon's retired service. The join is all GhostShopper needs.

**Finding a MAC another way.** If you set a button up some other way, press it once and run `sudo undash discover` on the Pi to list the MACs of presses that are not in your config (`sudo`, because the press log belongs to the service user). Before the Pi is running, capture a press from your laptop while it is on the same Wi-Fi:

```
nmcli -t -f DEVICE,TYPE dev | grep wifi          # your Wi-Fi interface, e.g. wlp2s0
sudo tcpdump -i <wifi-iface> -w /tmp/dash.pcap 'arp or udp port 67 or udp port 68'
# press the button, wait 10 seconds, then Ctrl-C
sudo chown $USER /tmp/dash.pcap
.venv/bin/undash discover --pcap /tmp/dash.pcap --config config.yaml
```

An empty list means the button did not join your Wi-Fi: check the password, and that the network offers 2.4 GHz with WPA2.

The Device Info page parser is tested against a button with firmware `40018220_US`. Other hardware revisions may lay the page out differently. If a value prints as "not shown", the button still received the Wi-Fi settings. Save the page with `curl -s http://192.168.0.1/ -o dash-page.html` while the button is in setup mode (this request sends no settings) and open an issue with it, with your serial and MAC removed.

## Block the buttons from the internet

Block every button from reaching the internet at your router. GhostShopper only needs the button to join Wi-Fi, which happens before it tries to reach Amazon. Blocking stops the button from talking to Amazon's servers, including any firmware update that could change or end this behavior.

Do it at the router, by MAC address:

1. Give each button a DHCP reservation so it always gets the same IPv4 address.
2. Add a firewall rule that drops all forwarded traffic from those addresses (or MACs, if your router filters by MAC) to the WAN, on every port and protocol, IPv4 and IPv6. Many routers call this "parental controls", "internet access", or "block device".
3. Keep local traffic allowed: the button still needs DHCP from the router and Wi-Fi association.

**A DNS blocklist is not enough.** Some Dash buttons may use a hardcoded DNS server such as **1.1.1.1** instead of the one DHCP hands out, so a Pi-hole (or any local DNS filter) alone may never see their lookups. Block the traffic itself at the router. If you also want DNS-level blocking, add a router rule that redirects or drops outbound port 53 and 853 from the buttons.

You can check the block from the Pi: `sudo tcpdump -ni wlan0 ether host <button-mac>` while you press the button should show DHCP and ARP, and no TCP connections that complete.

## ntfy setup

GhostShopper uses [ntfy](https://ntfy.sh) for two topics:

- a **notification topic** the Pi publishes to and your phone subscribes to;
- a **reply topic** your phone's **Bought it** and **Skip** buttons POST to, and the Pi reads over an outbound JSON stream.

The agent service always sends an ntfy access token (`NTFY_ACCESS_TOKEN`), so you need an ntfy user or account either way. Whether the topics themselves are private depends on where they live.

**What a reader of the notification topic gets.** Each pick notification carries the product and price, that pick's single-use reply token, and your ntfy access token. The access token is in there because ntfy action buttons send their own headers. With those, a reader could tap **Bought it** or **Skip** for you, and could make ntfy requests with your token. Nobody can buy anything this way: GhostShopper never purchases, and a false **Bought it** only changes the spend cap total and starts the cooldown.

**Option A: private topics (self-hosted ntfy, or ntfy Pro).** Only your token can read or write the topics. On a self-hosted server, set `auth-default-access: deny-all` in `server.yml`, then:

```
ntfy user add ghostshopper
ntfy access ghostshopper gs-notify-<random> rw
ntfy access ghostshopper gs-reply-<random> rw
ntfy token add ghostshopper        # prints tk_... -> NTFY_ACCESS_TOKEN on the Pi
```

Give this user access to these two topics only, so a leaked token reaches nothing else. On ntfy Pro, turn on **Reserve topic and configure access** when you subscribe, and deny access to everyone else.

On your phone, add your server with the `ghostshopper` user's credentials and subscribe to the notification topic.

**Option B: free ntfy.sh.** Free accounts cannot reserve topics (the **Reserve topic** switch needs ntfy Pro), so anyone who knows a topic name can read it. ntfy.sh also keeps recent messages for 12 hours, so a reader does not have to be subscribed when a pick goes out. The topic name is the only protection:

- Create both topics with **Generate name** in the **Subscribe to topic** dialog. Do not use a name someone could guess, such as `ghostshopper`.

  ![ntfy Subscribe to topic dialog with a generated name (an unused example) and Reserve topic greyed out behind ntfy Pro](docs/images/ntfy-subscribe.png)
- Treat both names like passwords. Keep them out of screenshots, issues, and anything you publish.
- Create the token under **Account → Access tokens**. It can reach everything your ntfy.sh account can, so use an account you keep for GhostShopper only.

![ntfy Create access token dialog with the label ghostshopper and Token never expires](docs/images/ntfy-create-token.png)

On your phone, sign in to the same ntfy.sh account and subscribe to the notification topic. If a topic name leaks, generate two new names, update `ntfy` in `config.yaml`, restart the agent (`sudo systemctl restart ghostshopper-agent`), resubscribe on your phone, and delete and recreate the access token.

## AWS setup

The cloud side is one CDK stack in `infra/` (Python, L1 constructs). It creates:

| Resource | Purpose |
|---|---|
| AgentCore Runtime `ghostshopper_buyer` and endpoint `ghostshopper_live` | Runs the Buyer: Nova Act in an AgentCore Browser session that reads one PriceCrow page per press |
| Secrets Manager secret | Holds your Nova Act API key (created with a placeholder) |
| Buyer execution role | Start, stop and connect to sessions of the managed AgentCore Browser; read the secret and its code; write logs |
| IAM user (Invoke credential) | One permission: `bedrock-agentcore:InvokeAgentRuntime` on that runtime and endpoint |

There is no browser profile and no Amazon login: the Buyer only reads PriceCrow.

Prerequisites: an AWS account and admin credentials on your workstation, Node.js 18+ (for `npx aws-cdk@2`), [uv](https://docs.astral.sh/uv/), `zip`, `curl`, `ar` (binutils), and a Nova Act API key from [nova.amazon.com/act](https://nova.amazon.com/act) (US amazon.com account).

**1. Build the Buyer package** (arm64, Python 3.13, direct code deployment, about 127 MB):

```
infra/build_buyer.sh            # writes build/buyer.zip
```

The script also bundles `libatomic.so.1` from Debian 12's `libatomic1` package (checked against a pinned SHA-256). Playwright's Node.js needs it and the AgentCore Python runtime lacks it. It is part of the GCC runtime, licensed GPLv3 with the GCC Runtime Library Exception.

**2. Deploy:**

```
cd infra
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
npx aws-cdk@2 bootstrap aws://<account-id>/us-east-1 --app ".venv/bin/python app.py"   # once per account and region
npx aws-cdk@2 deploy GhostShopper --app ".venv/bin/python app.py" \
  -c region=us-east-1 -c account=<account-id>
```

Pass the region and account with `-c`; otherwise the CDK CLI uses your AWS profile's default region. Note the outputs: `RuntimeArn`, `EndpointName`, `NovaActSecretArn`, `InvokeUserName`, `Region`.

**3. Store the Nova Act key** (the Buyer refuses to start while the placeholder is there). Two separate steps keep it out of your shell history:

```
read -rsp 'Nova Act API key: ' KEY; echo; echo "length ${#KEY}"
aws secretsmanager put-secret-value --region <Region> --secret-id <NovaActSecretArn> --secret-string "$KEY"; unset KEY
```

The key is a nova.amazon.com API key, so Nova Act runs on its free version: per Nova Act's notice, Amazon collects data on interactions, including in-browser screenshots, to improve the service. Here those screenshots show PriceCrow's public results page, nothing from your Amazon account.

**4. Create the Invoke credential access keys** for the Pi. The stack deliberately creates none, so the secret never sits in CloudFormation state:

```
aws iam create-access-key --user-name <InvokeUserName>
```

Copy `AccessKeyId` and `SecretAccessKey` into the Pi's env file (below), then clear your terminal scrollback, since the command printed the secret.

**5. Check the Invoke credential's permissions**, one resource per call (the simulator misreports several resources at once):

```
USER_ARN=$(aws iam get-user --user-name <InvokeUserName> --query User.Arn --output text)
for r in <RuntimeArn> <RuntimeArn>/runtime-endpoint/ghostshopper_live <RuntimeArn>/runtime-endpoint/DEFAULT; do
  aws iam simulate-principal-policy --policy-source-arn "$USER_ARN" \
    --action-names bedrock-agentcore:InvokeAgentRuntime --resource-arns "$r" \
    --query 'EvaluationResults[0].EvalDecision' --output text
done
aws iam simulate-principal-policy --policy-source-arn "$USER_ARN" \
  --action-names bedrock-agentcore:StartBrowserSession \
  --query 'EvaluationResults[].[EvalActionName,EvalDecision]' --output text
```

Expected: `allowed`, `allowed`, `implicitDeny`, then `implicitDeny` for `StartBrowserSession`.

**What the stack cannot do for you:** store the Nova Act key, create the access keys, create the ntfy topics and token, and the router and button steps above.

## Pi setup

The image contains the listener, the agent service and the `undash` CLI in `/opt/ghostshopper/venv`, two systemd units, and no secrets. You can write `config.yaml` and the env file on your laptop first and copy them over once the Pi is up.

**1. Flash the image.** Download `ghostshopper-*.img.xz` from a [GitHub release](../../releases) (or from the artifacts of a manual `image` workflow run) and write it with Raspberry Pi Imager (**Choose OS → Use custom**). When Imager offers OS customization, use it to set a hostname (for example `ghostshopper`), your own user and password, Wi-Fi, and SSH (on the Services tab). Then skip to step 3.

![Raspberry Pi Imager OS Customisation, General tab: hostname ghostshopper, username and password, and wireless LAN set](docs/images/imager-os-customisation.png)

**2. Without Imager's customization.** You can write the image with `dd` instead (replace `sdX` with your card, and check it first with `lsblk`):

```
xz -dc ghostshopper-*.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress
```

For Wi-Fi, re-insert the card and edit `wifi.nmconnection` on the small `bootfs` partition: uncomment every line below the first and set `ssid=` and `psk=`. The Pi copies this file into NetworkManager on every boot, and the password stays readable on that partition. Or plug the Pi into Ethernet instead.

Without customization the image has the CustomPiOS defaults: hostname `ghostshopperos`, user `pi`, password `raspberry`, SSH on. Change the password at first login with `passwd`.

**3. Boot and log in.** The first boot takes a few minutes while the root partition grows. Find the Pi in your router's device list, or try `<hostname>.local`:

```
ssh <user>@ghostshopper.local
```

If you set your own user in Imager, check that the default `pi` account is not also there with the known password: `getent passwd pi`. If it is, run `sudo passwd -l pi` to lock it.

**4. Copy your config and secrets.** Write `config.yaml` (see [Configuration and filter rules](#configuration-and-filter-rules)) and an env file (see [Environment variables](#environment-variables)) on your laptop. The env file is plain `NAME=value` lines without `export`, which is the format systemd reads. Then:

```
scp config.yaml ghostshopper.env <user>@ghostshopper.local:/tmp/
```

On the Pi:

```
sudo install -o root -g root -m 0644 /tmp/config.yaml /etc/ghostshopper/config.yaml
sudo install -o root -g ghostshopper -m 0640 /tmp/ghostshopper.env /etc/ghostshopper/env
rm /tmp/config.yaml /tmp/ghostshopper.env
sudo systemctl restart ghostshopper-agent ghostshopper-listener
systemctl status ghostshopper-agent ghostshopper-listener
```

Set the ownership on the Pi rather than copying onto the card from your laptop: the `ghostshopper` group exists only on the Pi.

`/etc/ghostshopper/env` is readable by root and the `ghostshopper` service user only. The agent service reads its AWS credentials from this file and nowhere else; make sure the `ghostshopper` user has no `~/.aws/credentials`.

**5. Check it.** Press a button and watch the agent's log:

```
journalctl -u ghostshopper-agent -f
```

A working press logs `press from <mac> accepted: order <id>`, and the pick notification follows about 30 to 40 seconds later. Lines you can ignore:

- `skipped, unmet condition check ConditionPathExists=/etc/ghostshopper/config.yaml` from a boot before you copied the config. The services do not start without that file; the restart in step 4 starts them.
- `ignored reply for order <id>: unknown` on the first start. With a new database, the agent asks ntfy for the latest message on the reply topic, which can be a reply from a test on another machine. It is for an order this Pi never made, so it is ignored.

If a press logs nothing, run `sudo undash discover`: a MAC listed there reached the Pi but is not in `config.yaml` (or is written differently). If that list is empty too, the Pi and the button are not on the same network segment.

**Without the image**, on any 64-bit Raspberry Pi OS:

```
sudo apt install python3-venv libpcap0.8
python3 -m venv /opt/ghostshopper/venv
/opt/ghostshopper/venv/bin/pip install "ghostshopper[pi] @ git+https://github.com/<you>/GhostShopper"
```

then copy the units from `image/src/modules/ghostshopper/filesystem/root/etc/systemd/system/` and the env template from `.../etc/ghostshopper/env`, and create the `ghostshopper` system user.

The listener needs `CAP_NET_RAW` and `CAP_NET_ADMIN` to sniff, which its unit grants. The agent service runs unprivileged.

## Configuration and filter rules

`/etc/ghostshopper/config.yaml` holds no secrets. Unknown keys (for example `password`, `api_key`, or the removed `dry_run`) are rejected, and the service exits naming every invalid field.

```yaml
daily_spend_cap: 40.00       # USD; today's "Bought it" picks, checked before each pick is sent
decision_minutes: 60         # how long a pick waits for Bought it / Skip

ntfy:
  url: https://ntfy.example.com
  notification_topic: gs-notify-<random>
  reply_topic: gs-reply-<random>

buyer:                       # from the CDK stack outputs
  region: us-east-1
  runtime_arn: arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/ghostshopper_buyer-abc123
  endpoint_name: ghostshopper_live

buttons:
  "ac:63:be:12:34:56":       # any case, colons or hyphens
    name: Dish soap
    query: dawn dish soap    # what you would type into PriceCrow's search box
    unit: Fluid Ounces       # Count, Pounds, Ounces, Kilograms, Grams, Milligrams,
                             # Fluid Ounces, Gallons, Liters, Milliliters, Cups, Quarts, Pints
    cooldown_days: 14        # presses are ignored this long after "Bought it"
    debounce_seconds: 30     # optional
    filters:                 # every rule is optional
      require_brand: Dawn
      exclude_words: [commercial, bucket, pro]
      allow_commercial: false
      min_quantity: 30       # in the unit above
      max_quantity: 120
      max_unit_price: 0.15   # dollars per unit
      prime_only: true
      max_price: 20.00       # dollars per package
```

**How the pick is made.** The Buyer reads every listing on PriceCrow's first results page: title, price, package size, price per unit, Prime, and the time PriceCrow recorded the price. Nova Act also tags each listing's brand, whether it is a refill, whether it is a commercial or bulk size, its pack count, and its scent. Then plain code checks each listing against your rules, in this order, and records the first rule it fails:

| Rule | A listing passes when |
|---|---|
| `prime_only` | it is Prime |
| `max_price` | its price is at most this |
| `max_unit_price` | its price per unit is at most this |
| `min_quantity`, `max_quantity` | its size (in your unit) is within the bounds |
| `require_brand` | the brand Nova Act read contains this word (so "Dawn Ultra" counts as Dawn); if the brand is unknown, the title contains it |
| `require_words` | every word appears in the title (whole words, any case) |
| `exclude_words` | no word appears in the title |
| `allow_refill: false` | it is known not to be a refill (unknown fails) |
| `allow_commercial: false` | it is known not to be a commercial size (unknown fails) |

The pick is the passing listing with the lowest price per unit, then the lower price, then PriceCrow's rank. PriceCrow rounds unit prices of 10¢ and up to whole cents; GhostShopper recomputes price ÷ size so near-ties are ordered correctly. The status page shows every checked listing with its verdict.

`prime_only` and `max_price` are also passed to PriceCrow's own filters, so the page already leaves those out.

## Environment variables

| Variable | Where | Purpose |
|---|---|---|
| `NTFY_ACCESS_TOKEN` | Pi, `/etc/ghostshopper/env` | ntfy access token for both topics. The agent service exits if it is unset. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Pi, `/etc/ghostshopper/env` | The Invoke credential (can only invoke the Buyer endpoint). |
| `AWS_REGION` | Pi, `/etc/ghostshopper/env` | Region of the stack. |
| `NOVA_ACT_API_KEY` | Buyer runtime only | Read from the Secrets Manager secret at Buyer start-up. The Pi does not need it; do not put it on the Pi. |

The Buyer runtime also gets `NOVA_ACT_SECRET_ARN` and `GS_REGION` from the stack.

Logs redact the values of `NTFY_ACCESS_TOKEN`, `NOVA_ACT_API_KEY`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN`, and any string shaped like a reply token.

## Using it

1. **Press the button.** The listener sees the wake-up packets (one press sends several; it debounces per button, 30 seconds by default) and hands the press to the agent service.
2. **Checks.** The press is ignored, with the reason logged, if the button has a pick in progress or is inside its cooldown. Presses from MACs not in the config are logged for `undash discover`.
3. **Lookup.** The Buyer opens PriceCrow's results page for the button's `query` and `unit` (about 30–40 seconds end to end) and returns the listings.
4. **Pick.** Your filter rules choose the best-value listing. If nothing passes, you get a notice saying how many listings were checked and which rule rejected most of them.
5. **Notification.** The pick arrives with three buttons:

   ![ntfy notification "Dish soap: best unit price": Dawn Original Dish Soap, 38 Fl Oz, $4.94 (13.0¢ per fluid ounce), Prime, with Open, Bought it and Skip buttons](docs/images/ntfy-example.png)

   The ntfy web app also adds **Copy link** and **Open link** for the notification's own link. Both go to the same PriceCrow page as **Open**.
   - **Open** opens the listing through PriceCrow's link, which takes you to Amazon and credits PriceCrow through the Amazon Associates program at no cost to you. It is a small way to pay for a free service GhostShopper relies on.
   - **Bought it** records the purchase: the price counts toward the daily spend cap and the cooldown starts.
   - **Skip** closes the pick; the next press starts fresh.
6. No reply within `decision_minutes` (60 by default) closes the pick as expired, and you get a notice:

   ![ntfy notice "Dish soap: order expired (decision_timeout): no reply in time."](docs/images/ntfy-expired.png)

**Prices can be up to 24 hours old.** PriceCrow may reuse a search for up to a day, and the notification shows the time PriceCrow recorded the price. The price Amazon shows at checkout is the one that applies.

**Status page:** `http://<pi-address>:8080/` shows recent presses and picks live, today's spend against the cap, and for each button the latest list of checked listings with their verdicts.

## Agent identification and why GhostShopper does not automate Amazon

**Why not amazon.com.** The first design had the Buyer read the product page and click Buy Now on amazon.com in the cloud browser. Amazon answers that browser with HTTP 503 ("Sorry! Something went wrong!"), with its default user agent, with an agent user agent, and with cryptographically signed requests (Web Bot Auth). Amazon's [Agent Policy](https://sellercentral.amazon.com/help/hub/reference/external/GS83KH2MA7HM69PH) asks agents not to circumvent measures that block or control agent access. So GhostShopper does not try: no proxies, no home-IP relay, no hiding the agent marker. Its Buyer sends no request to any Amazon store domain, and a route guard aborts any that the page or the model attempts. You do every Amazon interaction yourself.

**How it identifies itself.** Every request GhostShopper makes to a website says it is an agent:

| Where | How |
|---|---|
| Cloud browser (Nova Act on AgentCore) | The browser keeps its own user agent (which already names `Amazon-Bedrock-AgentCore-Browser`) with `NovaAct Agent/ghostshopper` appended. Nova Act asks custom user agents to keep the `NovaAct` marker. The override is set on the page before the first navigation and on every new page; the route guard sets the header on any request that still lacks it. Before navigating, the Buyer reads `navigator.userAgent` and stops with `user_agent_unverified` if the token is missing, and it fails the job if any website request leaves without it. Requests to AgentCore's own infrastructure on private IP addresses are the only exception. |
| Pi (ntfy, AWS, button setup page) | `ghostshopper/0.1 Agent/ghostshopper` |

**Being a good guest on PriceCrow.** PriceCrow's `robots.txt` allows automated access except to its `/go/` redirects, and GhostShopper never requests those: only your phone opens them. The Buyer loads exactly one results page per press, does not page through "load more", adds no delays or human-like pacing, does not solve or bypass any challenge (a challenge page fails the lookup with `site_blocked`), and every instruction to the model starts with: "You are an automated software agent, not a human. If asked whether you are a human, state that you are an automated agent."

## Security notes and known risks

- **Concurrent picks can exceed the daily spend cap.** The cap counts only picks you marked **Bought it** today. Two picks waiting for your reply at the same time are each checked against bought spend alone, so buying both can go over the cap. You see every price before you buy, so this is a known, accepted risk.
- **The status page has no login.** It shows no tokens or secrets, but it does show your picks. Keep it on your trusted LAN and never port-forward it. `/internal/press` accepts requests from the Pi itself only.
- **PriceCrow can change its page.** If its markup changes, lookups fail with `invalid_listings` rather than guessing; update `src/ghostshopper/buyer/runtime/pricecrow.py` and the fixture generator.
- **Model labels can be wrong.** Nova Act's brand, refill and commercial tags come from the listing titles and cards and are occasionally off (for example a squeeze bottle tagged as a refill). Rules on known numbers (price, size, unit price, Prime) are exact; the tag rules fail closed only when a tag is unknown.
- **The ntfy token is in the notification payload.** On free ntfy.sh, anyone who knows the notification topic name can read it. See [ntfy setup](#ntfy-setup).
- **Reply tokens** are 256-bit random values, single use, valid for the decision window, and only their SHA-256 hash is stored.

## Development

```
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,pi]"
.venv/bin/pytest                                    # no network, AWS, or Nova Act key needed
.venv/bin/pytest tests/test_rules.py --cov=ghostshopper.rules --cov-fail-under=95
.venv/bin/ruff check . && .venv/bin/mypy src/ghostshopper
```

Tests use fakes for the Buyer (`tests/fakes.py`), a synthetic PriceCrow results page (`tests/fixtures/pricecrow_results.html`, regenerate with `python tests/fixtures/make_pricecrow_fixture.py`; it copies the page structure, not PriceCrow's content), and recorded packets from `tests/fixtures/dash_press.pcap` (regenerate with `python tests/fixtures/make_dash_pcap.py`). A test fails if it reads any `AWS_*` or `NOVA_ACT_*` variable. Install `aws-cdk-lib` to also run the stack assertions in `tests/test_infra.py`.

Replay a capture through the listener: `undash-listener --pcap tests/fixtures/dash_press.pcap`. Run the agent service locally: `NTFY_ACCESS_TOKEN=... undash-agent --config config.yaml --db ./gs.sqlite --host 127.0.0.1`.

Run one live search through the deployed Buyer with your own AWS identity: `python infra/spikes/live_search.py --config config.yaml` (one PriceCrow page; the report goes to `infra/spikes/results/live_search.md`).

The spec and design live in `.kiro/specs/ghostshopper/`. The AWS spike scripts and results are in `infra/spikes/`.
