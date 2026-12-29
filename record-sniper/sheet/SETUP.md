# Your private Record Sniper page

A Google Sheet holds your wantlist; a small script turns it into a phone page. About 5 minutes, once, easiest on a computer.

1. Go to https://sheets.new and name the sheet `Record Sniper`.
2. In the sheet: **Extensions > Apps Script**.
3. Delete what is in `Code.gs`, paste all of [`Code.gs`](Code.gs), and save.
4. Click **+ > HTML**, name it exactly `Index`, delete what is there, paste all of [`Index.html`](Index.html), and save.
5. In the toolbar choose the function **setup** and click **Run**. Approve the permissions. Google says it "hasn't verified this app" because it is your own script: **Advanced > Go to ... (unsafe)**.
6. The execution log shows **Your key**. Copy it.
7. **Deploy > New deployment**, gear icon > **Web app**. Execute as: **Me**. Who has access: **Anyone**. Click Deploy and copy the **Web app URL** (it ends in `/exec`).
8. Your private link is that URL followed by `?key=YOUR_KEY`. Open it and bookmark it (on a phone: Add to Home Screen).
9. On the page's **Add** tab, paste the text of `full_wantlist.csv` and click **Import**.
10. In GitHub (Settings > Secrets and variables > Actions) add a secret named `SHEET_URL` with your private link.

"Anyone" means anyone who has the URL can reach the script, so it refuses every request without your key. Treat the link like a password. Never commit it.

From then on the scan reads the wantlist from the sheet (`WANTLIST_CSV` is no longer used) and writes prices and deals back. Run the workflow with **check-keys** to see `Sheet: OK`.

## Reading the page
- **Price**: the cheapest copy the last scan saw, with estimated shipping. Condition and pressing vary, so open the listing before buying.
- **VG+**: what Discogs suggests a VG+ copy is worth.
- **Tiers**: Tier 1 alerts at 75% of that value or less, Tier 2 at 65%, the rest at 60%.

If you later change `Code.gs` or `Index.html`: **Deploy > Manage deployments > edit (pencil) > Version: New version**, which keeps the same URL.
