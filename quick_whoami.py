# quick_whoami.py
import os, pickle
from googleapiclient.discovery import build
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

CLIENT = os.getenv("YT_CLIENT_SECRETS", "client_secret.json")
TOKEN  = os.getenv("YT_TOKEN_FILE", "token.json")
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

creds = None
if os.path.exists(TOKEN):
    with open(TOKEN, "rb") as f:
        creds = pickle.load(f)

if not creds or not getattr(creds, "valid", False):
    if creds and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
        creds.refresh(Request())
    else:
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT, SCOPES)
        creds = flow.run_local_server(port=0)
    with open(TOKEN, "wb") as f:
        pickle.dump(creds, f)

yt = build("youtube", "v3", credentials=creds)
me = yt.channels().list(part="snippet,statistics", mine=True).execute()
item = me["items"][0]
print("Channel title:", item["snippet"]["title"])
print("Channel ID   :", item["id"])
print("Subs         :", item["statistics"].get("subscriberCount"))
