from __future__ import annotations

import base64
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.header import decode_header
from pathlib import Path
from typing import Any

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
except ImportError:
    Request = None
    Credentials = None
    InstalledAppFlow = None
    build = None


@dataclass
class GoogleResult:
    ok: bool
    message: str
    data: dict | None = None


class GoogleAccountTool:
    """Google OAuth/API integration for FRIDAY.

    This is the API connection for the user's Google account. It is separate
    from FRIDAY's Playwright browser login. OAuth tokens never contain the
    user's Google password.

    Current access is intentionally read-focused:
      - Gmail: read mailbox / search / unread count
      - YouTube: view channel + subscriptions
      - Calendar: read upcoming events
      - Drive: view/search files
      - Contacts: view/search contacts

    Write actions (send mail, delete Drive files, change calendar, etc.) should
    be added later as dedicated confirmation-based tools.
    """

    SCOPES = [
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/contacts.readonly",
    ]

    def __init__(self):
        project_root = Path(__file__).resolve().parents[2]
        self.data_dir = project_root / "data" / "google"
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # Preferred location:
        self.credentials_path = self.data_dir / "credentials.json"
        # Also accept credentials.json in the project root for convenience.
        self.root_credentials_path = project_root / "credentials.json"
        self.token_path = self.data_dir / "token.json"

        self._creds = None

    # ------------------------------------------------------------------
    # OAuth
    # ------------------------------------------------------------------

    def _client_secrets_path(self) -> Path | None:
        if self.credentials_path.exists():
            return self.credentials_path
        if self.root_credentials_path.exists():
            return self.root_credentials_path
        return None

    def _load_credentials(self):
        if Credentials is None or Request is None:
            raise RuntimeError(
                "Google API support isn't installed. Run "
                "'python -m pip install google-api-python-client "
                "google-auth-httplib2 google-auth-oauthlib'."
            )

        creds = None
        if self.token_path.exists():
            try:
                creds = Credentials.from_authorized_user_file(
                    str(self.token_path),
                    self.SCOPES,
                )
            except Exception:
                creds = None

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                self.token_path.write_text(creds.to_json(), encoding="utf-8")
            except Exception:
                creds = None

        self._creds = creds if creds and creds.valid else None
        return self._creds

    def connect(self) -> GoogleResult:
        if InstalledAppFlow is None:
            return GoogleResult(
                False,
                "Google OAuth support isn't installed. Run python -m pip install "
                "google-api-python-client google-auth-httplib2 google-auth-oauthlib.",
            )

        secrets = self._client_secrets_path()
        if secrets is None:
            return GoogleResult(
                False,
                "Google credentials.json is missing. Download a Desktop OAuth client "
                "credentials file from your Google Cloud project and place it at "
                "data\\google\\credentials.json, then ask me to connect your Google account again.",
                {"expected_path": str(self.credentials_path)},
            )

        try:
            # A previous failed OAuth attempt can leave an unusable token file.
            # Remove it before starting a fresh explicit authorization flow.
            if self.token_path.exists():
                try:
                    self.token_path.unlink()
                except OSError:
                    pass

            flow = InstalledAppFlow.from_client_secrets_file(
                str(secrets),
                self.SCOPES,
            )
            creds = flow.run_local_server(
                host="localhost",
                port=0,
                authorization_prompt_message="",
                success_message="FRIDAY is connected to this Google account. You can close this tab.",
                open_browser=True,
            )
            self._creds = creds
            self.token_path.write_text(creds.to_json(), encoding="utf-8")
            profile = self.account_status()
            if profile.ok:
                return GoogleResult(
                    True,
                    "Google account connected. " + profile.message,
                    profile.data,
                )
            return GoogleResult(True, "Google account connected and the authorization token was saved.")
        except Exception as exc:
            return GoogleResult(False, f"I couldn't connect the Google account: {exc}")

    def disconnect(self) -> GoogleResult:
        try:
            if self.token_path.exists():
                self.token_path.unlink()
            self._creds = None
            return GoogleResult(True, "FRIDAY's saved Google authorization was removed from this PC.")
        except Exception as exc:
            return GoogleResult(False, f"I couldn't remove the saved Google authorization: {exc}")

    def _creds_or_error(self):
        creds = self._load_credentials()
        if not creds:
            return None, GoogleResult(
                False,
                "Your Google account is not connected to FRIDAY yet. Say: connect my Google account.",
            )
        return creds, None

    def _service(self, api: str, version: str):
        creds, error = self._creds_or_error()
        if error:
            return None, error
        try:
            return build(api, version, credentials=creds, cache_discovery=False), None
        except Exception as exc:
            return None, GoogleResult(False, f"I couldn't start the Google {api} service: {exc}")

    # ------------------------------------------------------------------
    # Account status
    # ------------------------------------------------------------------

    def account_status(self) -> GoogleResult:
        gmail, error = self._service("gmail", "v1")
        if error:
            return error
        try:
            profile = gmail.users().getProfile(userId="me").execute()
            email = profile.get("emailAddress", "your Google account")
            return GoogleResult(
                True,
                f"I'm connected to {email}. Gmail, YouTube, Calendar, Drive, and Contacts access is authorized.",
                {"email": email},
            )
        except Exception as exc:
            return GoogleResult(False, f"The Google token exists, but I couldn't verify the account: {exc}")

    # ------------------------------------------------------------------
    # Gmail
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_header_value(value: str) -> str:
        if not value:
            return ""
        out = []
        try:
            for part, enc in decode_header(value):
                if isinstance(part, bytes):
                    out.append(part.decode(enc or "utf-8", errors="replace"))
                else:
                    out.append(part)
            return "".join(out)
        except Exception:
            return value

    def gmail_unread_count(self) -> GoogleResult:
        gmail, error = self._service("gmail", "v1")
        if error:
            return error
        try:
            inbox = gmail.users().labels().get(userId="me", id="INBOX").execute()
            count = int(inbox.get("messagesUnread", 0))
            return GoogleResult(True, f"You have {count} unread emails in your Gmail inbox.", {"unread": count})
        except Exception as exc:
            return GoogleResult(False, f"I couldn't check unread Gmail messages: {exc}")

    def gmail_messages(self, limit: int = 5, query: str | None = None) -> GoogleResult:
        gmail, error = self._service("gmail", "v1")
        if error:
            return error
        try:
            request = {"userId": "me", "maxResults": max(1, min(limit, 10))}
            if query:
                request["q"] = query
            result = gmail.users().messages().list(**request).execute()
            refs = result.get("messages", [])
            if not refs:
                return GoogleResult(False, "I couldn't find any Gmail messages matching that request.")

            rows = []
            for ref in refs:
                msg = gmail.users().messages().get(
                    userId="me",
                    id=ref["id"],
                    format="metadata",
                    metadataHeaders=["From", "Subject", "Date"],
                ).execute()
                headers = {
                    h["name"].lower(): self._decode_header_value(h["value"])
                    for h in msg.get("payload", {}).get("headers", [])
                }
                rows.append({
                    "id": msg.get("id"),
                    "from": headers.get("from", "unknown sender"),
                    "subject": headers.get("subject", "(no subject)"),
                    "date": headers.get("date", ""),
                    "snippet": msg.get("snippet", ""),
                })

            spoken = []
            for i, row in enumerate(rows, 1):
                spoken.append(
                    f"{i}. From {row['from']}. Subject: {row['subject']}. "
                    f"{row['snippet'][:150]}"
                )
            return GoogleResult(
                True,
                "Here are the Gmail messages I found. " + " ".join(spoken),
                {"messages": rows},
            )
        except Exception as exc:
            return GoogleResult(False, f"I couldn't read Gmail: {exc}")

    # ------------------------------------------------------------------
    # YouTube account data
    # ------------------------------------------------------------------

    def youtube_profile(self) -> GoogleResult:
        yt, error = self._service("youtube", "v3")
        if error:
            return error
        try:
            result = yt.channels().list(
                part="snippet,statistics",
                mine=True,
            ).execute()
            items = result.get("items", [])
            if not items:
                return GoogleResult(
                    True,
                    "The Google account is connected, but I didn't find a YouTube channel on it.",
                )
            channel = items[0]
            snippet = channel.get("snippet", {})
            stats = channel.get("statistics", {})
            title = snippet.get("title", "your YouTube channel")
            subscribers = stats.get("subscriberCount")
            videos = stats.get("videoCount")
            extra = []
            if subscribers is not None:
                extra.append(f"{subscribers} subscribers")
            if videos is not None:
                extra.append(f"{videos} videos")
            suffix = ", ".join(extra)
            return GoogleResult(
                True,
                f"Your YouTube channel is {title}" + (f", with {suffix}." if suffix else "."),
                {"channel": channel},
            )
        except Exception as exc:
            return GoogleResult(False, f"I couldn't read your YouTube account: {exc}")

    def youtube_subscriptions(self, limit: int = 5) -> GoogleResult:
        yt, error = self._service("youtube", "v3")
        if error:
            return error
        try:
            result = yt.subscriptions().list(
                part="snippet",
                mine=True,
                maxResults=max(1, min(limit, 20)),
                order="relevance",
            ).execute()
            items = result.get("items", [])
            if not items:
                return GoogleResult(True, "I couldn't find any YouTube subscriptions on this account.")
            names = [
                item.get("snippet", {}).get("title", "Unknown channel")
                for item in items
            ]
            return GoogleResult(
                True,
                "Some of your YouTube subscriptions are: " + ", ".join(names) + ".",
                {"subscriptions": names},
            )
        except Exception as exc:
            return GoogleResult(False, f"I couldn't read your YouTube subscriptions: {exc}")

    # ------------------------------------------------------------------
    # Calendar
    # ------------------------------------------------------------------

    def calendar_upcoming(self, limit: int = 5) -> GoogleResult:
        cal, error = self._service("calendar", "v3")
        if error:
            return error
        try:
            now = datetime.now(timezone.utc).isoformat()
            result = cal.events().list(
                calendarId="primary",
                timeMin=now,
                maxResults=max(1, min(limit, 10)),
                singleEvents=True,
                orderBy="startTime",
            ).execute()
            events = result.get("items", [])
            if not events:
                return GoogleResult(True, "You don't have any upcoming events on your primary Google Calendar.")
            rows = []
            spoken = []
            for item in events:
                start = item.get("start", {}).get("dateTime") or item.get("start", {}).get("date", "")
                summary = item.get("summary", "(untitled event)")
                rows.append({"summary": summary, "start": start, "id": item.get("id")})
                spoken.append(f"{summary}, {start}")
            return GoogleResult(True, "Your upcoming calendar events are: " + "; ".join(spoken) + ".", {"events": rows})
        except Exception as exc:
            return GoogleResult(False, f"I couldn't read Google Calendar: {exc}")

    # ------------------------------------------------------------------
    # Drive
    # ------------------------------------------------------------------

    def drive_recent(self, limit: int = 5) -> GoogleResult:
        drive, error = self._service("drive", "v3")
        if error:
            return error
        try:
            result = drive.files().list(
                pageSize=max(1, min(limit, 10)),
                orderBy="modifiedTime desc",
                fields="files(id,name,mimeType,modifiedTime,webViewLink)",
            ).execute()
            files = result.get("files", [])
            if not files:
                return GoogleResult(True, "I couldn't find any files in Google Drive.")
            names = [f.get("name", "unnamed file") for f in files]
            return GoogleResult(
                True,
                "Your recently modified Google Drive files are: " + ", ".join(names) + ".",
                {"files": files},
            )
        except Exception as exc:
            return GoogleResult(False, f"I couldn't read Google Drive: {exc}")

    def drive_search(self, query: str, limit: int = 5) -> GoogleResult:
        drive, error = self._service("drive", "v3")
        if error:
            return error
        try:
            safe = query.replace("\\", "\\\\").replace("'", "\\'")
            result = drive.files().list(
                q=f"name contains '{safe}' and trashed = false",
                pageSize=max(1, min(limit, 10)),
                orderBy="modifiedTime desc",
                fields="files(id,name,mimeType,modifiedTime,webViewLink)",
            ).execute()
            files = result.get("files", [])
            if not files:
                return GoogleResult(False, f"I couldn't find a Drive file matching {query}.")
            names = [f.get("name", "unnamed file") for f in files]
            return GoogleResult(
                True,
                "I found these Google Drive files: " + ", ".join(names) + ".",
                {"files": files},
            )
        except Exception as exc:
            return GoogleResult(False, f"I couldn't search Google Drive: {exc}")

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    def contacts_search(self, query: str, limit: int = 5) -> GoogleResult:
        people, error = self._service("people", "v1")
        if error:
            return error
        try:
            result = people.people().connections().list(
                resourceName="people/me",
                pageSize=200,
                personFields="names,emailAddresses,phoneNumbers",
            ).execute()

            q = query.lower().strip()
            matches = []
            for person in result.get("connections", []):
                names = [x.get("displayName", "") for x in person.get("names", [])]
                emails = [x.get("value", "") for x in person.get("emailAddresses", [])]
                phones = [x.get("value", "") for x in person.get("phoneNumbers", [])]
                haystack = " ".join(names + emails + phones).lower()
                if q in haystack:
                    matches.append({
                        "name": names[0] if names else "Unnamed contact",
                        "email": emails[0] if emails else "",
                        "phone": phones[0] if phones else "",
                    })
                    if len(matches) >= limit:
                        break

            if not matches:
                return GoogleResult(False, f"I couldn't find a Google contact matching {query}.")

            spoken = []
            for item in matches:
                details = item["email"] or item["phone"] or "no email or phone shown"
                spoken.append(f"{item['name']}: {details}")
            return GoogleResult(True, "I found: " + "; ".join(spoken) + ".", {"contacts": matches})
        except Exception as exc:
            return GoogleResult(False, f"I couldn't search Google Contacts: {exc}")
