# Tax-Eye
Private tax command center for IRS and New York State tax periods, filing status, balance snapshots, payments, and a 2027 payoff planner. This is a manual tracker, not a tax filing or agency payment service.

## Deploy on Railway
1. Deploy this repository's `main` branch using its Dockerfile.
2. Attach a persistent volume at `/data` (single replica).
3. Configure a strong, unique `APP_PASSWORD` (at least 16 characters) in Railway Variables; never commit it. Rotate this variable to invalidate old login sessions.
4. Set the healthcheck path to `/health` and generate an HTTPS Railway domain.

## Local test
Run `LOCAL_DEV=1 DATA_DIR=./data APP_PASSWORD='replace-with-a-long-local-password' python app.py`, then visit `http://localhost:8080`. Never use LOCAL_DEV in production.

## Data handling
Records are stored in `/data/tax-eye.json` with atomic writes and revision checks; the password and tax data never belong in this public repository. Confirmed payments dated after the snapshot reduce its balance; payments on or before the snapshot are assumed included. Unknown balances stay unknown; all figures are manual and may omit future interest and penalties. Use the in-app backup export regularly. Do not store government credentials, SSNs or banking details.
