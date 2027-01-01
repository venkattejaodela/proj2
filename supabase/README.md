# Optional Supabase setup

1. Choose the **Free** plan in the [Supabase dashboard](https://supabase.com/dashboard). Create a dedicated project, save the database password privately and decline paid upgrades. Local preview needs none of these steps.
2. In SQL Editor, create a new query, paste [the migration](migrations/001_review_history.sql) and run it. This creates the review_history table and enables [row-level security](https://supabase.com/docs/guides/database/postgres/row-level-security).
3. Under Authentication → Users add your own email/password user and confirm it. Disable public sign-ups in Authentication settings. Copy your user's UUID. Only this account can access the reviewer.
4. Copy the project URL from Connect and the **publishable** key from Settings → API Keys. Never use a secret or service-role key. In PowerShell, stop the current server with Ctrl+C and replace the placeholders below.

```powershell
Set-Location D:\proj2
$env:SUPABASE_URL = 'https://YOUR-PROJECT-REF.supabase.co'
$env:SUPABASE_PUBLISHABLE_KEY = 'sb_publishable_REPLACE_ME'
$env:SUPABASE_OWNER_ID = 'YOUR-USER-UUID'
powershell.exe -NoProfile -File .\start-api.ps1
```

5. Open [the dashboard](http://127.0.0.1:8000/). Sign in with your user email and password. A new project should show empty history. The password goes directly to Supabase Auth. The browser keeps the access token in memory. Sign in again after refresh or expiry.
6. To verify persistence with a live review, stop the server and run `powershell.exe -NoProfile -File .\start-api.ps1 -Live` in the same window. Enter a Gemini key from a project with billing disabled. Sign in and submit `venkattejaodela/proj2` PR 1. After completion, restart the server in the same shell and sign in again. Confirm the same report appears without resubmitting.
7. To return to local mode, stop the server and open a new PowerShell window without those three variables.

The server validates each session with Supabase Auth and uses the user's JWT for PostgREST. It never needs the database password. Finished jobs include repository references, findings, errors and usage. Review text may quote source. The dashboard lists the latest 20 jobs. Older records remain in Supabase until removed. Monitor [free usage](https://supabase.com/pricing) and remove old records as needed. Active jobs do not survive restarts. If saving fails, including after token expiry, the job remains in memory with a warning. The hosted database and authentication require a live project to verify.
