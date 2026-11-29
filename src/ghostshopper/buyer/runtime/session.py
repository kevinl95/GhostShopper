"""One AgentCore Browser session per job (no profile, no Amazon login).

`BrowserSession` is a context manager that always stops the browser session exactly once
(Requirement 12.7). Inside it: Nova Act attached over CDP, the user agent override, a request
listener that fails the job on any request without the Agent token, a route guard that aborts
Amazon store and PriceCrow `/go/` requests, and `gate()` which reads `navigator.userAgent`
before any navigation (Requirements 13.2, 15.2-15.4).

AgentCore allows one automation connection per browser session (a second CDP client gets
HTTP 429), so the override goes through Nova Act's own Playwright connection:

1. `Emulation.setUserAgentOverride` on the first page through a page CDP session, before the
   first navigation;
2. the same override on every new page (popup, tab) as soon as Playwright reports it;
3. the route guard sets the `user-agent` header on any request that still lacks the token,
   which covers a new page's first request before step 2 lands.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from ghostshopper.buyer.runtime.flows import FlowError
from ghostshopper.buyer.runtime.pricecrow import is_blocked_request, is_internal_request
from ghostshopper.buyer.runtime.ua_keeper import browser_user_agent, verify_user_agent

log = logging.getLogger(__name__)

BROWSER_ID = "aws.browser.v1"
SESSION_TIMEOUT = 600


class NovaActDriver:
    """`Driver` over a NovaAct instance. Checks the request-listener flag around every call."""

    def __init__(self, session: BrowserSession) -> None:
        self._s = session

    @property
    def nova(self) -> Any:
        return self._s.nova

    def _check(self) -> None:
        if self._s.ua_violation:
            raise FlowError("user_agent_unverified", "a request went out without the Agent token")

    def navigate(self, url: str) -> int | None:
        self._check()
        self._s.document_status = None
        self.nova.go_to_url(url)
        self._check()
        return self._s.document_status

    def page_html(self) -> str:
        return str(self.nova.page.content())

    def act_get(self, prompt: str, schema: dict[str, Any]) -> tuple[Any, bool]:
        self._check()
        result = self.nova.act_get(prompt, schema=schema)
        self._check()
        return result.parsed_response, bool(result.matches_schema)


class BrowserSession:
    def __init__(
        self,
        *,
        region: str,
        name: str,
        client_factory: Callable[[str], Any] | None = None,
        nova_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.region = region
        self.name = name
        self._client_factory = client_factory
        self._nova_factory = nova_factory
        self.client: Any = None
        self.nova: Any = None
        self.user_agent: str | None = None
        self._cdp_sessions: list[Any] = []  # the override lives as long as its CDP session
        self._routed: set[int] = set()  # requests the route guard saw (and fixed if needed)
        self.ua_violation = False
        self.blocked_requests = 0
        self.document_status: int | None = None
        self._stopped = False
        self._lock = threading.Lock()
        self.driver = NovaActDriver(self)

    @property
    def session_id(self) -> str | None:
        return None if self.client is None else self.client.session_id

    # --- lifecycle --------------------------------------------------------------------

    def __enter__(self) -> BrowserSession:
        if self._client_factory is None:
            from bedrock_agentcore.tools.browser_client import BrowserClient

            self._client_factory = BrowserClient
        self.client = self._client_factory(self.region)
        try:
            self.client.start(
                identifier=BROWSER_ID, name=self.name, session_timeout_seconds=SESSION_TIMEOUT
            )
            self.attach()
        except BaseException:
            self.stop()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def attach(self) -> None:
        """Nova Act over CDP, the user agent override, then the listeners and route guard."""
        ws_url, headers = self.client.generate_ws_headers()
        if self._nova_factory is None:
            from nova_act import NovaAct

            self._nova_factory = NovaAct
        self.nova = self._nova_factory(
            cdp_endpoint_url=ws_url, cdp_headers=headers, starting_page="about:blank"
        )
        self.nova.start()
        page = self.nova.page
        context = page.context
        # The managed browser starts with its own tab (a New Tab page that sends Google
        # background requests without our override). Only Nova Act's page is used: close the rest.
        closed = 0
        for other in list(getattr(context, "pages", [])):
            if other is not page:
                try:
                    other.close()
                    closed += 1
                except Exception as exc:
                    log.warning("could not close a stray page: %s", type(exc).__name__)
        if closed:
            log.info("closed %d stray page(s) before navigating", closed)
        self.user_agent = browser_user_agent(str(page.evaluate("navigator.userAgent")))
        log.info("browser user agent override: %s", self.user_agent)
        self._override(page)
        context.on("page", self._override)
        context.on("requestfinished", self._check_sent)
        context.on("requestfailed", self._check_sent)
        context.on("response", self._on_response)
        context.route("**/*", self._route)

    def _override(self, page: Any) -> None:
        try:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Emulation.setUserAgentOverride", {"userAgent": self.user_agent})
            self._cdp_sessions.append(cdp)
        except Exception as exc:
            # The route guard still fixes the header; the gate and listener fail closed.
            log.warning("user agent override failed for a page: %s", type(exc).__name__)

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        nova, self.nova = self.nova, None
        self._cdp_sessions.clear()
        if nova is not None:
            try:
                nova.stop()
            except Exception as exc:
                log.debug("nova stop failed: %s", type(exc).__name__)
        if self.client is not None and self.client.session_id:
            try:
                self.client.stop()
            except Exception:
                log.exception("stopping browser session %s failed", self.client.session_id)

    # --- listeners --------------------------------------------------------------------

    def _route(self, route: Any) -> None:
        self._routed.add(id(route.request))
        url = str(route.request.url)
        if is_blocked_request(url):
            self.blocked_requests += 1
            log.info("blocked request to %s", url.split("?")[0][:80])
            route.abort()
            return
        headers = dict(route.request.headers)
        if is_internal_request(url):
            route.continue_()  # AgentCore infrastructure, not a website
            return
        if self.user_agent and not verify_user_agent(headers.get("user-agent")):
            headers["user-agent"] = self.user_agent
            route.continue_(headers=headers)
        else:
            route.continue_()

    def _check_sent(self, request: Any) -> None:
        """After a request: one the route guard never saw must already carry the token.

        Requests the guard saw had their user-agent header set by it (Chrome's own background
        requests, for example, start without the override), so they need no further check.
        """
        url = str(request.url)
        if id(request) in self._routed or is_blocked_request(url) or is_internal_request(url):
            return
        try:
            ua = request.headers.get("user-agent", "")
        except Exception:
            ua = ""
        if not verify_user_agent(ua):
            if not self.ua_violation:
                log.error("request without the Agent token: %s", url[:80])
            self.ua_violation = True

    def _on_response(self, response: Any) -> None:
        try:
            request = response.request
            if (
                request.resource_type == "document"
                and request.frame == request.frame.page.main_frame
            ):
                self.document_status = int(response.status)
        except Exception as exc:
            log.debug("response listener: %s", type(exc).__name__)

    def gate(self) -> None:
        """Fail closed unless navigator.userAgent carries the token. Run before navigating."""
        observed = None
        try:
            observed = self.nova.page.evaluate("navigator.userAgent")
        except Exception as exc:
            log.warning("could not read navigator.userAgent: %s", type(exc).__name__)
        if not verify_user_agent(observed) or self.ua_violation:
            raise FlowError("user_agent_unverified", "navigator.userAgent lacks the Agent token")
