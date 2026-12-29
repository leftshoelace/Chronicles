"""Command line: scan, watch, check, guide, import-discogs, deals."""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from .config import Config, load_config
from .db import Store
from .guide import build_guide
from .matching import is_match
from .http import HttpError, safe_error
from .models import Deal, Listing, WantItem
from .notify import Notifier
from . import sheet
from .scoring import buy_under, evaluate
from .spotify import SpotifyAuth, SpotifyClient, analyze, parse_playlist_ref, to_wants
from .sources import build_sources
from .sources.discogs import DiscogsClient, PriceGuide
from .sources.ebay import EbaySource
from .wantlist import load_wantlist, write_wantlist


class ScanFailed(Exception):
    """The scan couldn't do its job (bad keys, every source down, alerts undeliverable). Exits non-zero so a
    scheduled run turns red and GitHub emails you instead of failing silently."""


def scan(cfg: Config, store: Store, dry_run: bool = False, only: str | None = None) -> list[Deal]:
    if cfg.sheet_url:
        try:
            wants = sheet.fetch_wants(cfg.sheet_url)
        except (sheet.SheetError, ValueError) as e:
            raise ScanFailed(f"couldn't read the wantlist from your sheet: {e}") from None
        if not wants:
            raise ScanFailed("your sheet's wantlist is empty - import it on the page's Add tab")
        wants.sort(key=lambda w: w.tier or 9)  # check what you want most first
    else:
        wants = load_wantlist(cfg.path(cfg.wantlist))
    if only:
        wants = [w for w in wants if only.lower() in w.label.lower()]
    if cfg.quiet and not cfg.discogs_token:
        raise ScanFailed("DISCOGS_TOKEN is not set, so fair values can't be looked up")
    guide = PriceGuide(cfg, store)
    sources = build_sources(cfg, guide)
    if not sources:
        raise ScanFailed("no sources configured (add Discogs/eBay keys or shops)")
    print(f"[{datetime.now():%H:%M}] scanning {len(wants)} records across {', '.join(s.name for s in sources)}")
    attempts = failures = 0

    found: dict[str, Deal] = {}
    prices: list[dict] = []
    report_errors: list[str] = []

    def flush(deals_rows: list[dict] | None = None) -> None:
        if dry_run or not cfg.sheet_url or not (prices or deals_rows):
            return
        try:
            sheet.report(cfg.sheet_url, list(prices), deals_rows or [])
            prices.clear()
        except sheet.SheetError as e:
            report_errors.append(str(e))
            print(f"  ! couldn't update the sheet: {e}")

    for want in wants:
        ref = guide.reference(want)
        best: tuple[float, str] | None = None
        for src in sources:
            attempts += 1
            try:
                listings: list[Listing] = src.search(want, ref)
            except Exception as e:  # one broken source shouldn't stop the scan
                failures += 1
                who = "a record" if cfg.quiet else want.label
                print(f"  ! {src.name} failed for {who}: {safe_error(e) if cfg.quiet else e}")
                continue
            for l in listings:
                if not l.exact and not is_match(want, l.title, cfg.match_threshold, extra_text=l.condition):
                    continue
                if not l.is_auction and l.currency.upper() == cfg.currency.upper() and l.price > 0:
                    ship = l.shipping if l.shipping is not None else (0.0 if l.local else cfg.default_shipping)
                    if best is None or l.price + ship < best[0]:
                        best = (round(l.price + ship, 2), l.url)
                deal = evaluate(want, l, ref, cfg)
                if deal and (l.key not in found or deal.score > found[l.key].score):
                    found[l.key] = deal

        prices.append({
            "artist": want.artist, "title": want.title,
            "best_price": best[0] if best else None, "best_url": best[1] if best else None,
            # Only a real price guide or your own figure counts as "what it's worth".
            "vg_value": ref.value if ref and ref.basis != "Discogs lowest listing" else None,
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        if len(prices) >= 25:  # fill the page as the scan goes
            flush()

    if wants and guide.lookups and guide.failures == guide.lookups:
        raise ScanFailed("every Discogs lookup failed - check DISCOGS_TOKEN")
    if attempts and failures == attempts:
        raise ScanFailed("every source failed - check your keys and network")

    deals = sorted(found.values(), key=lambda d: (d.listing.local, d.score), reverse=True)
    fresh = [d for d in deals if dry_run or store.should_alert(d.listing.key, d.total, cfg.realert_drop_pct)]
    fresh = fresh[: cfg.max_alerts_per_scan]
    notifier = Notifier(cfg, dry_run=dry_run)
    if fresh and not dry_run and cfg.quiet and not notifier.has_remote_channel():
        raise ScanFailed("deals found but no alert channel is configured (set NTFY_TOPIC, DISCORD_WEBHOOK or email)")
    notifier.send(fresh)
    if fresh and not dry_run and (cfg.quiet or notifier.has_remote_channel()) and not notifier.delivered:
        # Don't record these as alerted: try again next run rather than lose the deal.
        raise ScanFailed("deals found but no alert could be delivered")
    if not dry_run:
        for d in fresh:
            store.record_alert(d)
    flush([{
        "found_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "kind": d.tier, "tier": d.want.tier,
        "artist": d.want.artist, "title": d.want.title, "total": d.total, "source": d.listing.source,
        "url": d.listing.url, "local": str(d.listing.local).lower(), "why": "; ".join(d.reasons),
    } for d in fresh])
    print(f"  {len(deals)} deal(s) found, {len(fresh)} new alert(s)")
    if failures:
        print(f"  ({failures} of {attempts} source searches failed)")
    if report_errors:
        raise ScanFailed("alerts were handled, but the sheet could not be updated")
    return fresh


def cmd_check_keys(cfg: Config) -> int:
    """Test each credential against the real service. Prints OK/FAILED, never a secret."""
    ok = True
    if not cfg.discogs_token:
        print("Discogs: MISSING - DISCOGS_TOKEN is not set")
        ok = False
    else:
        try:
            ident = DiscogsClient(cfg.discogs_token).get("/oauth/identity") or {}
            who = "" if cfg.quiet else f" (logged in as {ident.get('username', '?')})"
            print(f"Discogs: OK{who}" if ident.get("username") else "Discogs: FAILED - answered, but not as a logged-in user (token wrong?)")
            ok &= bool(ident.get("username"))
        except HttpError as e:
            hint = " - token rejected, regenerate it" if e.status == 401 else ""
            print(f"Discogs: FAILED ({safe_error(e)}){hint}")
            ok = False
    if cfg.ebay_client_id and cfg.ebay_client_secret:
        try:
            EbaySource(cfg)._auth()
            print("eBay: OK")
        except HttpError as e:
            print(f"eBay: FAILED ({safe_error(e)}) - check App ID / Cert ID are the Production pair")
            ok = False
    else:
        print("eBay: not set yet (skipped)")
    if cfg.sheet_url:
        try:
            print(f"Sheet: OK ({len(sheet.fetch_wants(cfg.sheet_url))} albums wanted)")
        except (sheet.SheetError, ValueError) as e:
            print(f"Sheet: FAILED - {e}")
            ok = False
    else:
        print("Sheet: not set (using WANTLIST_CSV)")
    n = Notifier(cfg)
    print("Alerts: " + ("a channel is configured (run test-notify to try it)" if n.has_remote_channel() else "no channel set yet (NTFY_TOPIC / DISCORD_WEBHOOK)"))
    return 0 if ok else 1


def cmd_test_notify(cfg: Config) -> int:
    n = Notifier(cfg)
    if not n.has_remote_channel():
        print("No alert channel configured (set NTFY_TOPIC, DISCORD_WEBHOOK, or [notify.email]).")
        return 1
    n.send_test()
    print("delivered via: " + (", ".join(n.delivered) or "nothing"))
    return 0 if n.delivered and not n.errors else 1


def cmd_check(cfg: Config, store: Store, args) -> int:
    want = WantItem(artist=args.artist, title=args.title, max_price=args.max)
    for w in _safe_wantlist(cfg):
        if w.key == want.key:
            want = w
            break
    ref = PriceGuide(cfg, store).reference(want)
    listing = Listing(source="manual", source_id="check", title=want.label, url="", price=args.price,
                      shipping=args.shipping, local=args.shipping is None, currency=cfg.currency)
    deal = evaluate(want, listing, ref, cfg)
    print(want.label)
    print(f"  fair value: {'$%.2f (%s)' % (ref.value, ref.basis) if ref else 'unknown (add a Discogs token or fair_value)'}")
    if ref and ref.lowest_listed:
        print(f"  cheapest on Discogs right now: ${ref.lowest_listed:.2f} ({ref.num_for_sale} for sale)")
    cap = buy_under(want, ref, cfg)
    if cap:
        print(f"  buy under: ${cap:.2f}")
    if deal:
        print(f"  => BUY ({deal.tier})")
        for r in deal.reasons:
            print(f"     • {r}")
    else:
        print("  => PASS — not a deal at that price")
    return 0


def cmd_guide(cfg: Config, store: Store, args) -> int:
    guide = PriceGuide(cfg, store)
    rows = [(w, guide.reference(w)) for w in load_wantlist(cfg.path(cfg.wantlist))]
    out = Path(args.output)
    out.write_text(build_guide(rows, cfg), encoding="utf-8")
    print(f"wrote {out.resolve()} ({len(rows)} records)")
    return 0


def cmd_import(cfg: Config, store: Store, args) -> int:
    client = DiscogsClient(cfg.discogs_token)
    items = []
    for w in client.user_wants(args.username):
        info = w.get("basic_information", {})
        # Discogs disambiguates duplicate names as "Name (2)" — strip that.
        artist = ", ".join(re.sub(r"\s\(\d+\)$", "", a.get("name", "")) for a in info.get("artists", []))
        items.append(WantItem(artist=artist, title=info.get("title", ""), discogs_id=w.get("id"),
                              notes=w.get("notes", "") or ""))
    out = Path(args.output)
    existing = {w.key: w for w in load_wantlist(out)} if out.exists() else {}
    for it in items:
        if it.key in existing:  # keep your max prices etc.
            existing[it.key].discogs_id = existing[it.key].discogs_id or it.discogs_id
        else:
            existing[it.key] = it
    write_wantlist(out, list(existing.values()))
    print(f"imported {len(items)} wants into {out} — fill in max_price for the ones you care about")
    return 0


def cmd_spotify(cfg: Config, store: Store, args) -> int:
    if not cfg.spotify_client_id:
        print("Set spotify client_id in config.toml (or SPOTIFY_CLIENT_ID). Setup steps are in the README.")
        return 2
    auth = SpotifyAuth(cfg.spotify_client_id, cfg.path("spotify_token.json"), cfg.spotify_redirect_uri)
    client = SpotifyClient(auth.access_token(open_browser=not args.no_browser))
    tracks: list[dict] = []
    if args.playlist:
        for ref in args.playlist:
            pid = parse_playlist_ref(ref)
            found = [{"id": pid, "name": ref}] if pid else client.find_playlists(ref)
            if not found:
                print(f"No playlist of yours is named {ref!r}.")
                return 2
            for pl in found:
                got = client.playlist_tracks(pl["id"])
                print(f"  read {len(got)} songs from playlist {pl.get('name') or pl['id']!r}")
                tracks += got
    if args.include_liked or not args.playlist:
        tracks += client.saved_tracks()
    try:
        top = client.top_artists()
    except Exception as e:  # top artists are a bonus signal; don't fail without them
        print(f"  (couldn't read top artists: {e})")
        top = []
    albums = analyze(tracks, top, min_liked=args.min_liked, min_fraction=args.min_fraction)
    wl_path = cfg.path(cfg.wantlist)
    have = {w.key for w in _safe_wantlist(cfg)}
    albums = [a for a in albums if WantItem(a.artist, a.title).key not in have][: args.limit]

    print(f"{len(tracks)} songs -> {len(albums)} album suggestions not already on your wantlist\n")
    for n, a in enumerate(albums, 1):
        print(f"{n:>3}. {a.artist} - {a.title}" + (f" ({a.year})" if a.year else "") + f"   [{a.reason()}]")
    if top:
        print("\nYour top artists: " + ", ".join(top[:10]))
    wants = to_wants(albums)
    out = Path(args.output)
    write_wantlist(out, wants)
    print(f"\nsaved to {out} - review it, or re-run with --add to put them on your wantlist")
    if args.add and wants:
        existing = _safe_wantlist(cfg)
        write_wantlist(wl_path, existing + wants)
        print(f"added {len(wants)} to {wl_path} - fill in max_price for the ones you care about")
    return 0


def cmd_deals(cfg: Config, store: Store, args) -> int:
    rows = store.recent_alerts(args.limit)
    if not rows:
        print("no alerts yet")
    for r in rows:
        loc = " 📍" if r["local"] else ""
        print(f"{r['last_alerted'][:16]}  {r['tier']:5}  ${r['total']:>7.2f}  {r['source']:<10} {r['want']}{loc}\n"
              f"{'':>20}{r['url']}")
    return 0


def _safe_wantlist(cfg: Config) -> list[WantItem]:
    try:
        return load_wantlist(cfg.path(cfg.wantlist))
    except FileNotFoundError:
        return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sniper", description="Find records on your wantlist selling below value.")
    ap.add_argument("-c", "--config", default="config.toml")
    ap.add_argument("-q", "--quiet", action="store_true", help="don't log records, prices, places or URLs")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="search every source once and alert on deals")
    s.add_argument("--dry-run", action="store_true", help="print deals, don't notify or remember them")
    s.add_argument("--only", help="only scan wants whose name contains this text")

    w = sub.add_parser("watch", help="scan forever on an interval")
    w.add_argument("--every", type=float, default=30, help="minutes between scans (default 30)")

    c = sub.add_parser("check", help="is this price a deal? (for flea markets, shops, FB listings)")
    c.add_argument("artist")
    c.add_argument("title")
    c.add_argument("price", type=float)
    c.add_argument("--shipping", type=float, help="omit for in-person/local")
    c.add_argument("--max", type=float, help="your max price, if not on the wantlist")

    g = sub.add_parser("guide", help="build a phone-friendly field guide with buy-under prices and search links")
    g.add_argument("-o", "--output", default="guide.html")

    i = sub.add_parser("import-discogs", help="pull your Discogs wantlist into the CSV")
    i.add_argument("username")
    i.add_argument("-o", "--output", default="wantlist.csv")

    sp = sub.add_parser("import-spotify", help="rank albums from your Spotify liked songs and suggest them as wants")
    sp.add_argument("--min-liked", type=int, default=2, help="liked songs needed from an album (default 2)")
    sp.add_argument("--min-fraction", type=float, default=0.3, help="...or this share of the album liked (default 0.3)")
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--playlist", action="append", metavar="NAME_OR_URL",
                    help='use this playlist instead of Liked Songs (repeatable; a name matches every playlist of yours '
                         'with that name, e.g. --playlist "road trip")')
    sp.add_argument("--include-liked", action="store_true", help="also count Liked Songs when using --playlist")
    sp.add_argument("--add", action="store_true", help="add the suggestions to your wantlist.csv")
    sp.add_argument("--no-browser", action="store_true", help="print the login URL instead of opening a browser")
    sp.add_argument("-o", "--output", default="suggestions.csv")

    sub.add_parser("check-keys", help="test your Discogs / eBay keys and report OK or FAILED")
    sub.add_parser("test-notify", help="send a test alert through every configured channel")

    d = sub.add_parser("deals", help="show recent alerts")
    d.add_argument("--limit", type=int, default=30)

    args = ap.parse_args(argv)
    cfg = load_config(args.config) if Path(args.config).exists() or args.config != "config.toml" else Config()
    cfg.quiet = cfg.quiet or args.quiet
    store = Store(cfg.path(cfg.db_path))
    try:
        if args.cmd == "check-keys":
            return cmd_check_keys(cfg)
        if args.cmd == "test-notify":
            return cmd_test_notify(cfg)
        if args.cmd == "scan":
            scan(cfg, store, dry_run=args.dry_run, only=args.only)
        elif args.cmd == "watch":
            while True:
                try:
                    scan(cfg, store)
                except Exception as e:
                    print(f"  ! scan failed: {e}", file=sys.stderr)
                time.sleep(args.every * 60)
        elif args.cmd == "check":
            return cmd_check(cfg, store, args)
        elif args.cmd == "guide":
            return cmd_guide(cfg, store, args)
        elif args.cmd == "import-discogs":
            return cmd_import(cfg, store, args)
        elif args.cmd == "import-spotify":
            return cmd_spotify(cfg, store, args)
        elif args.cmd == "deals":
            return cmd_deals(cfg, store, args)
    except ScanFailed as e:
        print(f"::error::Record Sniper scan failed: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        store.close()
    return 0
