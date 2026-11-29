# Requirements Document

## Introduction

GhostShopper revives retired Amazon Dash buttons. A Raspberry Pi detects a button press. The agent service applies deterministic order rules and asks the Buyer, a Nova Act workflow on AWS AgentCore Runtime, to look the product up on PriceCrow (pricecrow.com), a free site that ranks Amazon listings by price per unit. The Buyer reads the ranked listings. Plain-Python filter rules then pick the cheapest listing that matches the Button's rules. The user gets an ntfy notification with that pick and a PriceCrow link to it on Amazon. The user completes the purchase on Amazon themselves, then taps **Bought it** or **Skip**.

**Revision 2026-11-28.** Amazon refuses the AgentCore Browser with HTTP 503, also with Web Bot Auth request signing, and Amazon's Agent Policy forbids circumventing measures that block agents (see `infra/spikes/results/`). GhostShopper therefore never automates amazon.com. The cloud Buyer only reads PriceCrow. A human performs every Amazon interaction. This revision removes the Amazon browser profile and login, re-verification, Buy Now in the cloud, substitutes, and dry run.

The Pi image contains the listener and the agent service only. No x86 host, local Chrome, or Playwright runs on the Pi.

Out of scope: any mock store or S3 static site, any automated request to amazon.com, multi-retailer comparison, and price history.

## Glossary

- **GhostShopper**: The complete system described in this document.
- **Listener**: The Python process on the Raspberry Pi that sniffs ARP and DHCP traffic and detects Dash button presses.
- **Agent_Service**: The Python 3.10+ FastAPI process on the Raspberry Pi that owns order state, order rules, the SQLite database, the ntfy subscriber, and the Status_Page.
- **Order_Rules**: The plain-Python module, free of model calls and network I/O, that decides whether a press becomes an Order and which Listing becomes the Pick.
- **State_Machine**: The plain-Python module that defines legal Order_State transitions.
- **PriceCrow**: The website pricecrow.com, which ranks Amazon listings for a search by price per unit and links to each listing through a `/go/` redirect.
- **Buyer**: The Nova Act workflow deployed to AgentCore_Runtime that opens a PriceCrow results page in an AgentCore_Browser session and returns its Listings. The Buyer makes no purchase and sends no request to amazon.com.
- **Listing**: One PriceCrow result: ASIN, title, price, package quantity, unit, unit price, Prime flag, price timestamp, the `/go/` link path, and the Attributes.
- **Attributes**: Descriptive fields of a Listing that Nova Act reads from the page: brand, refill flag, commercial or bulk flag, pack count, and scent.
- **Filter_Rules**: The per-Button rules in the Config_File that a Listing must pass to be eligible.
- **Pick**: The eligible Listing with the lowest unit price, chosen by the Order_Rules.
- **Go_Link**: The absolute URL `https://pricecrow.com/go/<ASIN>…` taken from the Pick's result card. It redirects the user to the Amazon listing and credits PriceCrow through the Amazon Associates program.
- **Workflow_Client**: The Python interface the Agent_Service uses to invoke the Buyer. Tests replace the Workflow_Client with fakes.
- **Notifier**: The component that publishes notifications to the ntfy server.
- **CLI**: The `undash` command-line tool.
- **Status_Page**: The web page served by the Agent_Service that shows button presses and orders.
- **Config_File**: The YAML configuration file.
- **Button**: A physical Dash button identified by its MAC address in the Config_File.
- **Unconfigured_MAC**: A MAC address that appears in a press event and has no entry in the Config_File.
- **Press_Event**: A record of one detected button press, containing the MAC address and a UTC timestamp.
- **Debounce_Window**: The per-button interval after an accepted press during which the Listener drops further presses of the same Button. The default is 30 seconds.
- **Order**: A reorder attempt created from an accepted Press_Event.
- **Order_State**: One of pressed, quoted, awaiting_approval, placed, denied, expired, failed.
- **In_Flight_Order**: An Order in state pressed, quoted, or awaiting_approval.
- **Decision_Window**: The time the user has to answer a Pick notification. The default is 60 minutes, set by `decision_minutes` in the Config_File.
- **Cooldown**: The period of cooldown_days after the most recent Order in state placed for a Button, during which new presses of that Button are ignored.
- **Daily_Spend_Cap**: The configured maximum total price of Orders in state placed within one calendar day in the Agent_Service time zone.
- **Reply_Token**: A single-use random value bound to one Order, valid for the Decision_Window.
- **Reply_Topic**: The ntfy topic to which action buttons post the user's decision.
- **Notification_Topic**: The ntfy topic to which the Notifier publishes notifications.
- **ntfy_Access_Token**: The ntfy access token read from an environment variable and used on both topics.
- **AgentCore_Runtime**: Amazon Bedrock AgentCore Runtime, the hosting service for the Buyer.
- **AgentCore_Browser**: The managed cloud browser of Amazon Bedrock AgentCore.
- **Site_Block**: A PriceCrow response that is not a results page: an HTTP error, a CAPTCHA or bot challenge, or a page with no result cards and no "no results" message.
- **Invoke_Credential**: The IAM credential the Agent_Service uses to call the Buyer endpoint.
- **IaC_Stack**: The infrastructure-as-code definition that provisions AWS resources.
- **Image_Workflow**: The GitHub Actions workflow that builds the Raspberry Pi image with CustomPiOS.
- **Agent_User_Agent**: A user agent string that includes the token `Agent/ghostshopper`.
- **Agent_Policy**: Amazon's Agent Policy for automated agents interacting with Amazon services.
- **Router**: The home network router on which the user blocks Dash buttons from the internet.

## Requirements

### Requirement 1: Press Detection

**User Story:** As a home user, I want the Pi to detect presses of my Dash buttons, so that a press can start a reorder.

#### Acceptance Criteria

1. WHEN the Listener observes an ARP or DHCP packet that matches the Dash press signature, THE Listener SHALL create a Press_Event containing the source MAC address and the UTC timestamp.
2. WHEN the Listener creates a Press_Event, THE Listener SHALL send the Press_Event to the Agent_Service by HTTP POST.
3. WHERE a pcap file path is supplied, THE Listener SHALL read packets from the pcap file instead of a live network interface.
4. WHEN the Listener finishes reading a pcap file, THE Listener SHALL exit with status code 0.
5. IF the Agent_Service does not return a 2xx response to a Press_Event POST, THEN THE Listener SHALL retry the POST up to 3 times at 5-second intervals and log each failure.
6. IF all retries of a Press_Event POST fail, THEN THE Listener SHALL log the dropped Press_Event and continue sniffing.
7. THE Listener SHALL send the Agent_User_Agent in every HTTP request.

### Requirement 2: Per-Button Debounce

**User Story:** As a home user, I want one physical press to cause one order attempt, so that button bounce does not trigger duplicates.

#### Acceptance Criteria

1. WHEN the Listener accepts a Press_Event for a MAC address, THE Listener SHALL start a Debounce_Window for that MAC address.
2. WHILE a Debounce_Window is active for a MAC address, THE Listener SHALL drop further Press_Events from that MAC address.
3. THE Listener SHALL use a Debounce_Window of 30 seconds when the Config_File sets no debounce value for the Button.
4. WHERE the Config_File sets a debounce value for a Button, THE Listener SHALL use that value as the Debounce_Window for that Button.
5. THE Listener SHALL track Debounce_Windows independently for each MAC address.

### Requirement 3: Deterministic Press Rules

**User Story:** As a home user, I want the rules that start a reorder to be plain code, so that a model cannot decide on its own.

#### Acceptance Criteria

1. THE Order_Rules SHALL decide every accept, ignore, pick, and no-pick outcome without calling any model.
2. WHEN the Agent_Service receives a Press_Event for a Button that has an In_Flight_Order, THE Agent_Service SHALL ignore the press and create no Order.
3. WHILE a Button is in Cooldown, THE Agent_Service SHALL ignore presses of that Button and create no Order.
4. WHEN the Agent_Service receives a Press_Event for a Button that is neither in flight nor in Cooldown, THE Agent_Service SHALL create an Order in state pressed.
5. WHEN the Agent_Service receives a Press_Event for an Unconfigured_MAC, THE Agent_Service SHALL record the Press_Event for the Status_Page and discovery, and SHALL create no Order.
6. WHEN the Agent_Service ignores a press, THE Agent_Service SHALL record the reason (in_flight, cooldown, or unconfigured) in the press log.

### Requirement 4: PriceCrow Search

**User Story:** As a home user, I want the agent to look up current unit prices for my product, so that I can buy the best-value listing.

#### Acceptance Criteria

1. WHEN an Order enters state pressed, THE Agent_Service SHALL request a search from the Buyer through the Workflow_Client with the Button's query, unit, prime_only, and max_price settings.
2. THE Buyer SHALL open only PriceCrow results pages for the requested query and unit, with PriceCrow's own Prime and price filters applied when configured.
3. THE Buyer SHALL return every result card on the page as a Listing validated by a Pydantic schema.
4. THE Buyer SHALL read the ASIN, price, quantity, unit price, Prime flag, price timestamp, and Go_Link path from the result card markup, and SHALL read the Attributes with Nova Act `act_get` using a Pydantic schema.
5. THE Buyer SHALL accept a Go_Link path only if it matches `/go/<ASIN>` with an optional numeric `s` parameter, and SHALL NOT open any Go_Link.
6. THE Buyer SHALL send no request to amazon.com or any other Amazon retail domain.
7. IF PriceCrow returns a Site_Block, THEN THE Buyer SHALL stop without retrying and report `site_blocked`, and THE Agent_Service SHALL move the Order to state failed with reason site_blocked and send a notification.
8. IF the Buyer returns data that does not validate, THEN THE Agent_Service SHALL move the Order to state failed with reason invalid_listings and send a notification.
9. WHEN the Buyer returns valid Listings, THE Agent_Service SHALL store them with the Order and move the Order to state quoted.

### Requirement 5: Filter Rules and Pick

**User Story:** As a home user, I want smart filtering, so that the pick is the cheapest listing that is actually what I want.

#### Acceptance Criteria

1. THE Config_File SHALL define, per Button, the Filter_Rules: require_brand, require_words, exclude_words, allow_refill, allow_commercial, min_quantity, max_quantity, max_unit_price, prime_only, and max_price. Each rule is optional.
2. THE Order_Rules SHALL treat a Listing as eligible only if it passes every configured Filter_Rule.
3. THE Order_Rules SHALL compare words and brand case-insensitively, match require_words and exclude_words against the title, and match require_brand against the brand Attribute or, when the brand is unknown, against the title.
4. THE Order_Rules SHALL choose as the Pick the eligible Listing with the lowest unit price, breaking ties by lower price and then by PriceCrow rank.
5. IF no Listing is eligible, THEN THE Agent_Service SHALL move the Order to state failed with reason no_match and send a notification that states how many Listings were checked and the most common rejection reason.
6. THE Order_Rules SHALL record, for each Listing, whether it was eligible and the first rule it failed, and THE Status_Page SHALL show this for the latest Order of each Button.

### Requirement 6: Pick Notification and Decision

**User Story:** As a home user, I want the pick on my phone with a link, so that I can buy it myself and tell GhostShopper what I did.

#### Acceptance Criteria

1. WHEN the Order_Rules choose a Pick and the Daily_Spend_Cap check passes, THE Agent_Service SHALL create a Reply_Token, move the Order to state awaiting_approval, and publish a notification to the Notification_Topic.
2. THE Notifier SHALL word the notification as "<button>: <title> is $<price> (<unit price> per <unit>), price as of <time>." and SHALL add "Prime" when the Pick is Prime.
3. THE Notifier SHALL attach three action buttons: **Open** (a view action with the Go_Link), **Bought it**, and **Skip**.
4. THE Notifier SHALL configure Bought it and Skip to POST a JSON body containing order_id, token, and decision (bought or skip) to the Reply_Topic on the ntfy server, with the ntfy_Access_Token as a header.
5. THE notification SHALL state that the Amazon price at checkout applies and may differ from the PriceCrow price.
6. WHEN the Agent_Service receives a valid bought reply within the Decision_Window, THE Agent_Service SHALL move the Order to state placed and record the Pick price as spent.
7. WHEN the Agent_Service receives a valid skip reply, THE Agent_Service SHALL move the Order to state denied.
8. IF the Decision_Window passes without a valid reply, THEN THE Agent_Service SHALL move the Order to state expired.
9. WHEN an Order reaches state denied, expired, or failed, THE Notifier SHALL publish a notification stating the final state and reason.

### Requirement 7: Reply Token Security

**User Story:** As a home user, I want replies to be authentic and single-use, so that nobody else can mark an order.

#### Acceptance Criteria

1. WHEN the Agent_Service creates a Pick notification, THE Agent_Service SHALL generate a Reply_Token from a cryptographically secure random source.
2. THE Agent_Service SHALL accept each Reply_Token for exactly one reply.
3. THE Agent_Service SHALL treat a Reply_Token as expired when the Decision_Window ends.
4. IF a reply contains an unknown, used, or expired Reply_Token, THEN THE Agent_Service SHALL ignore the reply and write a log entry containing the order_id and the rejection reason.
5. IF a reply does not match the order_id bound to the Reply_Token, THEN THE Agent_Service SHALL ignore the reply and write a log entry.
6. IF a reply carries a decision other than bought or skip, THEN THE Agent_Service SHALL ignore the reply and write a log entry.
7. THE Agent_Service SHALL store only a hash of each Reply_Token in the SQLite database.

### Requirement 8: Outbound ntfy Subscription

**User Story:** As a home user, I want the Pi to receive my replies without opening my home network, so that the setup stays safe.

#### Acceptance Criteria

1. THE Agent_Service SHALL subscribe to the Reply_Topic through an outbound ntfy JSON stream.
2. THE Agent_Service SHALL listen on no inbound reachability path beyond the local network, and SHALL require no tunnel or public callback URL.
3. THE Agent_Service SHALL send the ntfy_Access_Token as a header on the stream request and on every publish request.
4. IF the ntfy stream disconnects, THEN THE Agent_Service SHALL reconnect with exponential backoff capped at 60 seconds and log each disconnect.
5. WHEN the ntfy stream reconnects, THE Agent_Service SHALL resume from the last processed message identifier.
6. THE Agent_Service SHALL read the ntfy_Access_Token from an environment variable.
7. THE Config_File SHALL define the ntfy server URL, the Notification_Topic, and the Reply_Topic.
8. IF the ntfy_Access_Token environment variable is unset at startup, THEN THE Agent_Service SHALL exit with a message that names the variable.

### Requirement 9: Daily Spend Cap

**User Story:** As a home user, I want a daily limit, so that a busy day of presses cannot run up a large bill.

#### Acceptance Criteria

1. THE Agent_Service SHALL compute spend for the Daily_Spend_Cap as the sum of the Pick prices of Orders in state placed within the current day.
2. WHEN the Order_Rules choose a Pick, THE Agent_Service SHALL check whether the spend today plus the Pick price exceeds the Daily_Spend_Cap before sending the notification.
3. IF the check fails, THEN THE Agent_Service SHALL move the Order to state failed with reason spend_cap and send a notification that names the Pick and its price.
4. THE Agent_Service SHALL run the spend-cap check and the transition to awaiting_approval as one atomic SQLite transaction.

### Requirement 10: Order State Machine

**User Story:** As a maintainer, I want a strict order state machine, so that illegal state changes are impossible.

#### Acceptance Criteria

1. THE State_Machine SHALL allow only these transitions: pressed to quoted, pressed to failed, quoted to awaiting_approval, quoted to failed, awaiting_approval to placed, awaiting_approval to denied, and awaiting_approval to expired.
2. IF a transition outside the allowed set is requested, THEN THE State_Machine SHALL reject the transition, leave the Order state unchanged, and log the rejected transition.
3. THE State_Machine SHALL treat placed, denied, expired, and failed as terminal states.
4. WHEN the State_Machine accepts a transition, THE Agent_Service SHALL persist the new state with a UTC timestamp in the SQLite database.
5. WHEN the Agent_Service starts, THE Agent_Service SHALL move each Order found in state pressed or quoted to state failed with reason interrupted and send a notification.
6. WHEN the Agent_Service starts, THE Agent_Service SHALL keep each Order in state awaiting_approval and keep its Reply_Token valid until the end of its original Decision_Window.

### Requirement 11: Human Purchase Only

**User Story:** As a user who respects Amazon's rules, I want every Amazon interaction to be mine, so that GhostShopper never acts as an agent on Amazon.

#### Acceptance Criteria

1. THE Buyer, the Agent_Service, and the CLI SHALL send no request to amazon.com or any other Amazon retail domain.
2. THE Buyer SHALL place no order and SHALL hold no Amazon login, cookie, or credential.
3. THE IaC_Stack SHALL create no AgentCore_Browser profile.
4. THE Notifier SHALL send the Go_Link for the user to open, and THE user SHALL complete any purchase on Amazon.

### Requirement 12: Cloud Buyer

**User Story:** As a home user, I want the page reading to run in the cloud, so that the Pi stays small.

#### Acceptance Criteria

1. THE Buyer SHALL run as a Nova Act workflow deployed to AgentCore_Runtime.
2. THE Buyer SHALL drive an AgentCore_Browser session and SHALL use no local Chrome, Playwright installation, or user_data_dir on the Pi.
3. THE Agent_Service SHALL call the Buyer only through the Workflow_Client interface.
4. THE Agent_Service SHALL authenticate to the Buyer endpoint with the Invoke_Credential.
5. IF the Buyer endpoint is unreachable or returns an error, THEN THE Agent_Service SHALL move the Order to state failed with reason buyer_unavailable and send a notification.
6. THE Buyer SHALL read the Nova Act API key from an environment variable and SHALL not write the key to logs.
7. WHEN the Buyer ends a session, THE Buyer SHALL close the AgentCore_Browser session.

### Requirement 13: Polite Automation of PriceCrow

**User Story:** As a user of a free service, I want GhostShopper to be a good guest on PriceCrow, so that the service is not burdened or deceived.

#### Acceptance Criteria

1. THE Buyer SHALL load at most one PriceCrow results page per Order and SHALL perform no pagination or "load more" beyond the first results page.
2. THE Buyer SHALL respect PriceCrow's robots.txt and SHALL NOT request any `/go/` path.
3. THE Buyer SHALL perform page interaction at the pace Nova Act produces and SHALL add no delay or input pattern intended to imitate human behavior.
4. THE Buyer SHALL NOT solve, bypass, or circumvent any CAPTCHA, bot challenge, or other access-control measure, and SHALL report a Site_Block instead.
5. WHEN a page asks whether the actor is a human, THE Buyer SHALL answer that the actor is an automated agent.
6. THE Go_Link sent to the user SHALL be the link from PriceCrow's result card, so that PriceCrow is credited when the user buys.

### Requirement 14: (removed)

Amazon re-verification no longer applies, because the Buyer holds no Amazon login (Requirement 11).

### Requirement 15: Agent Identification

**User Story:** As a user who respects website rules, I want the system to identify itself as an agent, so that sites can tell it apart from a person.

#### Acceptance Criteria

1. THE Agent_Service SHALL send the Agent_User_Agent in every outbound HTTP request, including ntfy requests and Workflow_Client requests.
2. THE Buyer SHALL keep the AgentCore_Browser's own user agent and append `NovaAct Agent/ghostshopper` on every page target before the first navigation.
3. WHEN the Buyer starts a browser session, THE Buyer SHALL read navigator.userAgent from the page and confirm that the value contains `Agent/ghostshopper`.
4. IF the observed user agent lacks `Agent/ghostshopper`, THEN THE Buyer SHALL stop the session before navigating and report an error that the Agent_Service records as reason user_agent_unverified.
5. THE README SHALL describe how GhostShopper identifies itself and why it does not automate amazon.com.

### Requirement 16: Status Page

**User Story:** As a home user, I want a status page, so that I can see presses and orders as they happen.

#### Acceptance Criteria

1. THE Status_Page SHALL show a list of recent Press_Events with MAC address, timestamp, and outcome.
2. THE Status_Page SHALL show a list of Orders with Button name, Pick title, Order_State, price, unit price, Go_Link, and timestamps.
3. WHEN a Press_Event arrives or an Order changes state, THE Status_Page SHALL update within 2 seconds without a manual reload.
4. THE Status_Page SHALL show the current spend total toward the Daily_Spend_Cap.
5. THE Status_Page SHALL show, for the latest Order of each Button, each checked Listing with its unit price and its eligibility or first failed rule.
6. THE Status_Page SHALL show no Reply_Token and no secret value.

### Requirement 17: YAML Configuration

**User Story:** As a home user, I want to configure buttons in one YAML file, so that setup is simple and reviewable.

#### Acceptance Criteria

1. THE Config_File SHALL define, for each Button keyed by MAC address, the fields name, query, unit, quantity_note (optional), cooldown_days, and the Filter_Rules.
2. THE Config_File SHALL define the global fields daily spend cap, decision_minutes (default 60), and ntfy settings.
3. THE Config_File SHALL contain no secret value, and THE Agent_Service SHALL read the ntfy_Access_Token and AWS credentials from environment variables.
4. WHEN the Agent_Service loads the Config_File, THE Agent_Service SHALL validate every field and its type, including that unit is one PriceCrow supports.
5. IF the Config_File fails validation, THEN THE Agent_Service SHALL exit with a message that names each invalid field.
6. IF two Button entries have the same MAC address after case normalization, THEN THE Agent_Service SHALL reject the Config_File.
7. THE Agent_Service SHALL normalize MAC addresses to lowercase colon-separated form.

### Requirement 18: Button Setup Command

**User Story:** As a home user, I want a setup command for a new button, so that I can join it to my Wi-Fi without the Amazon app.

#### Acceptance Criteria

1. WHEN the user runs `undash setup` with a Wi-Fi SSID and password while connected to the button ConfigureMe access point, THE CLI SHALL send an HTTP GET to http://192.168.0.1/ with the query parameters amzn_ssid and amzn_pw.
2. THE CLI SHALL URL-encode the SSID and password in the GET request.
3. WHEN the button responds, THE CLI SHALL print the serial number, MAC address, firmware version, and battery level.
4. IF the button does not respond within 10 seconds, THEN THE CLI SHALL exit with a non-zero status and a message that the ConfigureMe access point is unreachable.
5. THE CLI SHALL write the Wi-Fi password to no file and no log.
6. THE CLI SHALL send the Agent_User_Agent in the GET request.

### Requirement 19: Button Discovery Command

**User Story:** As a home user, I want to discover the MAC of a new button, so that I can add it to the config.

#### Acceptance Criteria

1. WHEN the user runs `undash discover`, THE CLI SHALL list the MAC addresses of recorded presses that are not in the Config_File.
2. THE CLI SHALL show for each listed MAC address the press count and the timestamp of the most recent press.
3. WHEN no unconfigured press has been recorded, THE CLI SHALL print a message that no unconfigured buttons were seen.
4. WHERE a pcap file path is supplied, THE CLI SHALL run discovery against the pcap file.

### Requirement 20: Test Coverage

**User Story:** As a maintainer, I want automated tests for the rules and state machine, so that changes do not break ordering logic.

#### Acceptance Criteria

1. THE test suite SHALL cover every Order_Rules outcome, including in-flight ignore, Cooldown ignore, each Filter_Rule rejection, Pick tie-breaking, no_match, and spend_cap.
2. THE test suite SHALL cover every allowed and every disallowed State_Machine transition.
3. THE test suite SHALL cover Reply_Token validation for valid, unknown, used, and expired tokens.
4. THE test suite SHALL cover the Decision_Window expiry with a controllable clock.
5. THE test suite SHALL replay recorded pcap files through the Listener to test press detection and debounce.
6. THE test suite SHALL test the Buyer's PriceCrow parsing against a saved PriceCrow results page fixture, without network access.
7. THE test suite SHALL run without network access, AWS credentials, or a Nova Act API key.
8. THE test suite SHALL reach at least 95 percent line coverage of the Order_Rules and State_Machine modules.

### Requirement 21: Pi Image Build

**User Story:** As a maintainer, I want a CI-built Pi image, so that users can flash a ready system.

#### Acceptance Criteria

1. THE Image_Workflow SHALL build a minimal CustomPiOS image that contains the Listener and the Agent_Service.
2. THE Image_Workflow SHALL trigger on workflow_dispatch and on release tags matching v*.
3. THE Image_Workflow SHALL run on no ordinary push event.
4. WHEN the Image_Workflow completes, THE Image_Workflow SHALL publish the image as a workflow artifact.
5. WHEN the Image_Workflow runs on a v* tag, THE Image_Workflow SHALL attach the image to the matching GitHub release.
6. THE Image_Workflow SHALL embed no secret value in the image.

### Requirement 22: AWS Provisioning

**User Story:** As an AWS account owner, I want one command set to provision the cloud pieces with least privilege, so that the Pi can invoke only the Buyer.

#### Acceptance Criteria

1. THE IaC_Stack SHALL define its resources in AWS CDK.
2. THE IaC_Stack SHALL create an IAM identity whose policy allows invoking only the specific AgentCore_Runtime endpoint of the Buyer.
3. THE IaC_Stack SHALL grant the Invoke_Credential no permission to start browser sessions or invoke other runtimes.
4. THE IaC_Stack SHALL grant the Buyer execution role only the permissions the Buyer needs: start, stop, and connect to sessions of the managed AgentCore_Browser, read the Nova Act key secret and its code, and write logs.
5. THE README SHALL document the deploy steps and how to create the Invoke_Credential access keys.
6. THE design document SHALL record each step that the IaC_Stack cannot perform.

### Requirement 23: README

**User Story:** As a new user, I want a README that walks me through hardware, network, and compliance, so that I can set the system up safely.

#### Acceptance Criteria

1. THE README SHALL describe the hardware setup: Raspberry Pi model, network placement, and button setup with `undash setup`.
2. THE README SHALL explain how to block the buttons from the internet at the Router.
3. THE README SHALL state that some buttons may hardcode DNS server 1.1.1.1, so that a Pi-hole alone may not block them.
4. THE README SHALL list the environment variables for the Nova Act API key, the ntfy_Access_Token, and AWS credentials.
5. THE README SHALL explain the Filter_Rules with an example.
6. THE README SHALL explain that the user buys on Amazon, why GhostShopper does not automate amazon.com, and that PriceCrow is credited through the Go_Link.
7. THE README SHALL state that PriceCrow prices may be up to 24 hours old and that the Amazon price at checkout applies.

## Verified Platform Capabilities, Gaps, and Assumptions

### Confirmed (2026-11-27 to 2026-11-28)

- Amazon returns HTTP 503 ("Sorry! Something went wrong!") to the AgentCore Browser for www.amazon.com, with the default user agent, with `NovaAct Agent/ghostshopper` appended, and with Web Bot Auth signing enabled. Amazon's [Agent Policy](https://sellercentral.amazon.com/help/hub/reference/external/GS83KH2MA7HM69PH) requires agents not to circumvent measures that block or control agent access.
- PriceCrow returns HTTP 200 with result cards to the AgentCore Browser with the agent user agent. Its robots.txt allows all paths except `/go/`. Its About page states that results come from current or cached Amazon data, a search may be reused for up to 24 hours, and a refresh analyzes up to 69 listings. PriceCrow participates in the Amazon Associates program.
- PriceCrow results pages have the form `/cheapest-<query-slug>-per-<unit-slug>`, a search form at `/search` with `keywords` and `unit_type`, and filters `prime_only`, `min_price`, `max_price`, and a strict-match option. Each result card carries `/go/<ASIN>?s=<n>` links.
- The AgentCore user agent mechanism (CDP override with auto-attach) was verified on the first page, a popup, and a new tab (spike 1). The Buyer package is 127 MB compressed and 421 MB unpacked (spike 3, size half).

### Gaps

- PriceCrow publishes no terms of use and no API. The page structure can change without notice. The Buyer fails with invalid_listings rather than guessing when the markup changes.
- PriceCrow's strict-match option may be applied in the page script rather than in the URL. The Filter_Rules give the same control deterministically, so the design does not depend on it.
- Whether the user agent override holds while Nova Act is attached still needs the Nova Act half of spike 3.

### Assumptions

- The user's Amazon purchase happens outside GhostShopper. The bought reply is the only purchase signal, and the Pick price stands in for the amount spent.
- The Decision_Window defaults to 60 minutes because the user completes the purchase before replying.
- Filter_Rules are optional per Button. A Button with no Filter_Rules picks the lowest unit price on the page.
