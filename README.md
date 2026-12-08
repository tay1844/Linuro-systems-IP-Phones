# IP Phone Document Management System

Runs entirely on your own computer. Your documents are not sent anywhere by this application.

## Start
Windows: see **READ ME FIRST.txt** (double-click **START.bat**).
macOS / Linux: run `./start.sh`.

## Load your data
**Upload & History** > either "Upload a whole folder" or paste the folder path and "Import folder".
The path import also remembers each file's real location. Start with one small folder and check the results.

## How things are decided
- **Fields** come from column headings (Excel/CSV/Word tables) or "Label: value" lines. Unrecognised values
  stay searchable under "Original values". Nothing is guessed to fill a blank.
  To teach it your own heading names, add them to `ALIASES` in `dms/analyze.py` (affects new uploads).
- **Year**: year chosen at upload, else sheet name, file name, folder name, then record date.
  New years appear automatically; "+ Year" adds one by hand. Correct a file via **Details**, a row via **Correct**.
- **Dates** written like 03/04/2025 are read as day/month/year.
- **Total IP Phones** = unique serial numbers / MAC addresses. Status and warranty use the newest record of each phone.
- **Categories** come from filled fields and keywords, so check them and correct where needed.
- **Re-uploading** the same folder skips unchanged files. A changed file is added as a further version;
  the old one is kept, so its rows still appear in search.

## Limits
- Scanned PDFs and pictures are stored but their text is not read (no OCR). They are flagged.
- `.doc` needs Microsoft Word or LibreOffice for full extraction. Outlook `.pst` files are not read.
- "Open file" opens a read-only stored copy. To keep changes, save under a new name and upload it.
- Password-protected files cannot be read.

## Safety and backup
- Originals on your disk are only read. Copies are kept, with folder structure, in `data/originals`.
- The system has no delete function.
- **Back up the `data` folder** regularly (stop the system first). It is not encrypted; use BitLocker
  or similar, and follow your office IT policy.
- Only this computer can connect. Office-network sharing needs `DMS_HOST=0.0.0.0` and has no HTTPS:
  ask your IT team before doing that.
- Forgotten password: `.venv\Scripts\python app.py --reset-password`
