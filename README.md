# 🛍️ Vinted Auto-Relist

Automatically back up, delete, and re-list all your Vinted items in one go — pushing everything back to the top of search results without paying for bumps.

> Built for [vinted.co.uk](https://www.vinted.co.uk) · Works on Mac & Windows

---

## ✨ Why This Exists

Vinted's search ranks newer listings higher. Re-listing your items is the free way to get visibility again — but doing it manually for 20+ items is tedious. This tool automates the whole process.

---

## 🔄 How It Works (3 Phases)

```
Phase 1 — Backup       Scrape all item data (title, description, price, photos)
                       → saved to backup/<date>/ (keeps the 2 newest versions)

Phase 2 — Delete       Delete each active item from Vinted one by one
                       (sold items are never deleted)

Phase 3 — Re-list      Fill in new listings via a browser bookmarklet
  (bookmarklet)        (auto-fills: title, description, price, photos;
                        dropdowns are selected by hand)
```

Each phase pauses and asks for confirmation before continuing — so you can stop and resume at any point.

---

## 🚀 Setup

### 1. Clone & install

```bash
git clone https://github.com/ssps6210/vinted-relist.git
cd vinted-relist

python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate

pip install -r requirements.txt
playwright install chromium
```

### 2. Configure

```bash
cp config.example.json config.json
```

Edit `config.json` with your Vinted login credentials:

```json
{
  "email": "your-email@example.com",
  "password": "your-password"
}
```

> ⚠️ `config.json` is in `.gitignore` — it will never be committed.

---

## ▶️ Run

```bash
python3 vinted_relist.py
```

The script will open a Chrome window and guide you through each phase interactively.

### Phase 1 — Backup
- Navigates to your Wardrobe page
- Scrapes all active listings (skips sold/reserved items automatically)
- Downloads photos and saves everything to `backup/<YYYY-MM-DD>/<item_id>/`
- Re-running on the same day resumes the same version
- Keeps the 2 newest versions; asks before deleting older ones
- Old flat `backup/<item_id>/` folders are migrated automatically on start

### Phase 2 — Delete
- Deletes each listing one by one
- **Sold items are protected:** an item is only deleted when the page shows
  active-listing controls (Bump / Mark as reserved). Otherwise the script stops
  and asks you to check it manually — sold listings keep your transaction record.
- Falls back to manual deletion with a prompt if automation fails

### Phase 3 — Re-list (Bookmarklet)
- Starts a local server on `localhost:8765`
- Bookmarklet lives in the Chrome bookmarks bar as **Fill Vinted**
  (when `bookmarklet.txt` changes, paste its content into the bookmark URL)
- Each item: click **Sell now** → click **Fill Vinted** → title, description,
  price and photos are filled in
- Prices are filled as plain numbers (`£16.00` → `16`, `£2.50` → `2.5`)
- Select Category / Brand / Condition / Material by hand, submit, then press Enter

> Coordinate-based auto-clicking (PyAutoGUI) was removed from the main flow —
> it was too brittle. `auto_click.py` is kept as an optional standalone tool.

---

## 📂 File Structure

```
vinted-relist/
├── vinted_relist.py       Main script (Phase 1, 2 & 3)
├── auto_click.py          Optional standalone coordinate auto-clicker
├── category_config.json   Item → Category/Brand/Condition mapping
├── config.json            Your credentials (NOT committed — create from example)
├── config.example.json    Template for config.json
├── requirements.txt       Python dependencies
├── backup/<date>/         Item data + photos, 2 newest versions (NOT committed)
├── bookmarklet.txt        Generated bookmarklet (auto-created, NOT committed)
└── cookies.json           Session cookies (auto-created, NOT committed)
```

---

## ⚙️ Requirements

- Python 3.10+
- Google Chrome with 「Fill Vinted」bookmarklet in toolbar (set up once)
- A Vinted account with active listings

---

## ⚠️ Notes

- This tool uses [Playwright](https://playwright.dev/python/) to control a real browser — it mimics normal user behaviour, but use it responsibly.
- Vinted may update its page structure over time; selectors in the script may need updating if things break.
- **Sold items are automatically skipped** during backup — they won't be deleted or re-listed.

---

## ☕ Support

If this saved you time, consider buying me a coffee!

<a href="https://www.buymeacoffee.com/ssps6210noa" target="_blank">
  <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" style="height:60px;width:217px;" />
</a>

---

## Tags

`#vinted` `#automation` `#python` `#playwright` `#reselling` `#relist` `#productivity`
