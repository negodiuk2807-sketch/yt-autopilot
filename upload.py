"""Загрузка на YouTube через Data API v3 (OAuth refresh token из секретов)."""
import datetime as dt
import os
import time

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def _service():
    creds = Credentials(
        None,
        refresh_token=os.environ["REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["CLIENT_ID"],
        client_secret=os.environ["CLIENT_SECRET"],
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_video(path, title, description, tags, publish_at=None, thumbnail=None):
    """publish_at — aware datetime (запланированная публикация) или None (сразу публично)."""
    yt = _service()
    clean_tags, size = [], 0
    for t in tags:
        if size + len(t) + 1 > 450:
            break
        clean_tags.append(t)
        size += len(t) + 1
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": clean_tags,
            "categoryId": os.environ.get("YT_CATEGORY_ID", "27"),  # 27 = Образование
            "defaultLanguage": "ru",
            "defaultAudioLanguage": "ru",
        },
        "status": {
            "privacyStatus": "private" if publish_at else "public",
            "selfDeclaredMadeForKids": False,
            "embeddable": True,
        },
    }
    if publish_at:
        body["status"]["publishAt"] = (
            publish_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"))
    media = MediaFileUpload(str(path), mimetype="video/mp4", resumable=True,
                            chunksize=8 * 1024 * 1024)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp, retries = None, 0
    while resp is None:
        try:
            status, resp = req.next_chunk()
            if status:
                print(f"  загружено {int(status.progress() * 100)}%", flush=True)
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 8:
                retries += 1
                time.sleep(2 ** retries)
                continue
            raise
        except (ConnectionError, TimeoutError, OSError):
            if retries >= 8:
                raise
            retries += 1
            time.sleep(2 ** retries)
    vid = resp["id"]
    print("Видео загружено:", f"https://youtu.be/{vid}")
    if thumbnail:
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(
                str(thumbnail), mimetype="image/jpeg")).execute()
            print("Обложка установлена")
        except Exception as e:  # noqa: BLE001  (нужен подтверждённый канал)
            print("Обложку поставить не удалось:", e)
    return vid
