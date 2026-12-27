"""Send deal alerts: console, phone push (ntfy), Discord, email."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from .config import Config
from .http import HttpError, request, safe_error
from .models import Deal, Listing, WantItem


def format_deal(d: Deal) -> tuple[str, str]:
    """Return (title, body) for a deal."""
    l = d.listing
    icon = "🔥" if d.tier == "STEAL" else "💰"
    title = f"{icon} {d.tier}: {d.want.label}"
    ship = "ship est." if d.shipping_assumed else "ship"
    ship_amt = d.total - l.price
    lines = [f"${l.price:.2f} + ${ship_amt:.2f} {ship} = ${d.total:.2f}  ·  {l.source}"]
    if l.is_auction:
        hrs = f"{d.hours_left:.1f}h" if d.hours_left is not None else "?"
        lines.append(f"⏱ Auction — current bid, ends in {hrs} (will likely go higher)")
    if l.local:
        lines.append(f"📍 LOCAL — go check it out{': ' + l.location if l.location else ''}")
    elif l.location:
        lines.append(f"Ships from {l.location}")
    lines += [f"• {r}" for r in d.reasons]
    if d.want.min_condition:
        lines.append(f"Check grade (you want {d.want.min_condition}+)")
    lines.append(l.title)
    lines.append(l.url)
    return title, "\n".join(lines)


class Notifier:
    def __init__(self, cfg: Config, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.delivered: list[str] = []  # channels that accepted a message
        self.errors: list[str] = []

    def has_remote_channel(self) -> bool:
        e = self.cfg.email
        return bool(self.cfg.ntfy_topic or self.cfg.discord_webhook or (e and e.get("to") and e.get("smtp_host")))

    def send(self, deals: list[Deal]) -> None:
        if not deals:
            return
        for d in deals:
            title, body = format_deal(d)
            if (self.cfg.notify_console and not self.cfg.quiet) or self.dry_run:
                print(f"\n{title}\n{body}")
            if self.dry_run:
                continue
            self._try(self._ntfy, d, title, body)
            self._try(self._discord, d, title, body)
        if not self.dry_run:
            self._try(self._email, deals)

    def send_test(self) -> None:
        """Push a harmless test message through every configured channel."""
        want = WantItem("Record Sniper", "Test alert")
        listing = Listing(source="test", source_id="test", title="Notifications are working",
                          url="https://github.com", price=1.0, currency=self.cfg.currency)
        self.send([Deal(want=want, listing=listing, total=1.0, shipping_assumed=False, reference=None,
                        tier="DEAL", score=1.0, reasons=["this is only a test"], flip_profit=None)])

    def _try(self, fn, *args) -> None:
        name = fn.__name__.strip("_")
        try:
            if fn(*args):
                self.delivered.append(name)
        except (HttpError, OSError, smtplib.SMTPException) as e:
            self.errors.append(name)
            print(f"  ! notification via {name} failed: {safe_error(e)}")  # never print URLs: they hold secrets

    def _ntfy(self, d: Deal, title: str, body: str) -> None:
        if not self.cfg.ntfy_topic:
            return False
        ascii_title = title.encode("ascii", "ignore").decode().strip()  # HTTP headers must be latin-1
        tags = ["fire" if d.tier == "STEAL" else "moneybag"] + (["round_pushpin"] if d.listing.local else [])
        request(
            f"{self.cfg.ntfy_server}/{self.cfg.ntfy_topic}", method="POST", data=body,
            headers={
                "Title": ascii_title,
                "Click": d.listing.url,
                "Tags": ",".join(tags),
                "Priority": "5" if d.tier == "STEAL" or d.listing.local else "4",
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
        return True

    def _discord(self, d: Deal, title: str, body: str) -> None:
        if not self.cfg.discord_webhook:
            return False
        request(self.cfg.discord_webhook, method="POST", data={"content": f"**{title}**\n{body}"[:1990]})
        return True

    def _email(self, deals: list[Deal]) -> None:
        e = self.cfg.email
        if not e or not e.get("to") or not e.get("smtp_host"):
            return False
        msg = EmailMessage()
        steals = sum(d.tier == "STEAL" for d in deals)
        msg["Subject"] = f"Record Sniper: {len(deals)} deal(s)" + (f", {steals} steal(s)" if steals else "")
        msg["From"] = e.get("from") or e.get("username") or e["to"]
        msg["To"] = e["to"]
        msg.set_content("\n\n".join("\n".join(format_deal(d)) for d in deals))
        port = int(e.get("smtp_port", 587))
        ctx = ssl.create_default_context()
        if port == 465:
            server = smtplib.SMTP_SSL(e["smtp_host"], port, context=ctx, timeout=30)
        else:
            server = smtplib.SMTP(e["smtp_host"], port, timeout=30)
            server.starttls(context=ctx)
        with server:
            if e.get("username"):
                server.login(e["username"], e.get("password", ""))
            server.send_message(msg)
        return True
