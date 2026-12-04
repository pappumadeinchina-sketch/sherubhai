# Asset Inventory & Node Backup Orchestrator

A fast, white-theme multi-computer file browser, backup staging vault, uploader, and custom `.txt` note creator with **Render 24/7 cloud hosting** and **Backblaze B2** cloud storage support.

## Quick Local Start

1. Double-click `start.bat` or run:
   ```bat
   python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
   ```
2. Open `http://localhost:8000` in your browser and copy the **CMD** or **PowerShell** command from the **Connect / Help** tab.

---

## Deploy 24/7 on Render + Backblaze B2

Deploying on Render lets all your PCs connect to one permanent HTTPS/WSS URL (`https://your-app.onrender.com`) without keeping your main PC powered on 24/7, while Backblaze B2 permanently stores your backed-up files and SQLite inventory across Render restarts.

1. **Create a private Backblaze B2 Bucket & App Key**:
   - In Backblaze B2, create a **Private** bucket (e.g., `my-pc-asset-vault`).
   - Under **App Keys**, create a new **Application Key** restricted to that bucket (capabilities: `listBuckets`, `listFiles`, `readFiles`, `writeFiles`, `deleteFiles`) and copy both the `keyID` and the secret `applicationKey`. *(Avoid pasting the secret Master Key in public or code.)*
2. **Push this folder to a GitHub repository** (`.gitignore` automatically excludes `data/`, `.env`, `node_modules/`, and `frontend/dist/`).
3. **Create the Web Service on Render**:
   - In Render Dashboard, click **New + -> Blueprint** (uses `render.yaml`) or **New + -> Web Service** -> **Docker** (uses `Dockerfile`).
   - Set **Environment Variables**:
     - `ORCH_AUTH_TOKEN`: any long random secret string (keeps your node pairing command stable across deploys)
     - `B2_KEY_ID`: your Backblaze B2 Application Key ID
     - `B2_APPLICATION_KEY`: your Backblaze B2 Application Key Secret
     - `B2_BUCKET_NAME`: your exact Backblaze B2 bucket name
4. **Connect any Windows PC**:
   - Open `https://your-app.onrender.com`, go to **Connect / Help**, copy the **CMD** or **PowerShell** command, and run it on your laptop or PC.
