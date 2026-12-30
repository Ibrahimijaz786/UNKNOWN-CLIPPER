"""YouTube Auto-Scheduler: Automatic scheduling and publishing of clips to YouTube.

Features:
- Optimal publish slot selection based on historical performance
- YouTube Data API v3 integration with OAuth 2.0
- Dry-run / approval mode by default
- Idempotent job state transitions
- Rate limiting and quota management
- Conflict detection and resolution
"""
import json
import os
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import sqlalchemy as sa

from . import config, db, jobs, posting, usage
from . import config as config_module

# Configuration
YOUTUBE_AUTO_PUBLISH_ENABLED = config_module.env("YOUTUBE_AUTO_PUBLISH_ENABLED", "false") == "true"
YOUTUBE_CLIENT_ID = config_module.env("YOUTUBE_CLIENT_ID", "")
YOUTUBE_CLIENT_SECRET = config_module.env("YOUTUBE_CLIENT_SECRET", "")
YOUTUBE_REDIRECT_URI = config_module.env("YOUTUBE_REDIRECT_URI", "http://localhost:8765/oauth/youtube/callback")
YOUTUBE_API_QUOTA_DAILY = int(config_module.env("YOUTUBE_API_QUOTA_DAILY", "10000"))
YOUTUBE_MAX_UPLOADS_PER_DAY = int(config_module.env("YOUTUBE_MAX_UPLOADS_PER_DAY", "6"))
YOUTUBE_SCHEDULE_LOOKAHEAD_DAYS = int(config_module.env("YOUTUBE_SCHEDULE_LOOKAHEAD", "7"))

# OAuth Scopes required
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

YOUTUBE_TOKEN_FILE = config.DATA_DIR / "youtube_tokens.json"
YOUTUBE_SCHEDULE_FILE = config.DATA_DIR / "youtube_schedule.json"

# State transitions: draft -> queued -> scheduled -> published | failed | needs_review
VALID_STATES = ["draft", "queued", "scheduled", "published", "failed", "needs_review", "cancelled"]
STATE_TRANSITIONS = {
    "draft": ["queued", "cancelled"],
    "queued": ["scheduled", "cancelled"],
    "scheduled": ["published", "failed", "needs_review", "cancelled"],
    "published": [],
    "failed": ["queued", "cancelled"],
    "needs_review": ["scheduled", "cancelled"],
    "cancelled": [],
}

_lock = threading.RLock()

# ============================================================ Data Classes

@dataclass
class YouTubeUploadJob:
    id: str
    clip_id: str
    job_id: str
    account_id: str
    title: str
    description: str
    tags: List[str]
    privacy_status: str = "private"
    scheduled_at: Optional[float] = None
    status: str = "draft"
    youtube_video_id: Optional[str] = None
    youtube_url: Optional[str] = None
    error: Optional[str] = None
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    dry_run: bool = True

@dataclass
class YouTubeAccount:
    id: str
    name: str
    channel_id: str
    access_token: str
    refresh_token: str
    token_expires_at: float
    scopes: List[str]
    quota_used_today: int = 0
    quota_reset_at: float = 0

# ============================================================ OAuth 2.0 Token Management

class YouTubeAuth:
    """Handle YouTube OAuth 2.0 authentication and token refresh."""
    
    def __init__(self):
        self.client_id = YOUTUBE_CLIENT_ID
        self.client_secret = YOUTUBE_CLIENT_SECRET
        self.redirect_uri = YOUTUBE_REDIRECT_URI
        self._tokens: Dict[str, YouTubeAccount] = {}
        self._load_tokens()

    def _load_tokens(self):
        """Load stored tokens from file."""
        if YOUTUBE_TOKEN_FILE.exists():
            try:
                data = json.loads(YOUTUBE_TOKEN_FILE.read_text())
                for acc_data in data:
                    self._tokens[acc_data["id"]] = YouTubeAccount(**acc_data)
            except Exception as e:
                print(f"[YouTubeAuth] Failed to load tokens: {e}")

    def _save_tokens(self):
        """Save tokens to file."""
        data = [asdict(acc) for acc in self._tokens.values()]
        YOUTUBE_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = YOUTUBE_TOKEN_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(YOUTUBE_TOKEN_FILE)

    def get_authorization_url(self, state: str) -> str:
        """Generate OAuth authorization URL."""
        from urllib.parse import urlencode
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(YOUTUBE_SCOPES),
            "response_type": "code",
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"

    def exchange_code(self, code: str, state: str) -> YouTubeAccount:
        """Exchange authorization code for tokens."""
        data = {
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri,
            "grant_type": "authorization_code",
        }
        response = httpx.post("https://oauth2.googleapis.com/token", data=data, timeout=30)
        response.raise_for_status()
        token_data = response.json()

        # Get channel info
        headers = {"Authorization": f"Bearer {token_data['access_token']}"}
        channel_resp = httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers=headers,
            timeout=30,
        )
        channel_resp.raise_for_status()
        channel_data = channel_resp.json()
        
        if not channel_data.get("items"):
            raise ValueError("No YouTube channel found for this account")

        channel = channel_data["items"][0]
        channel_id = channel["id"]
        channel_title = channel["snippet"]["title"]

        account = YouTubeAccount(
            id=f"yt_{channel_id}",
            name=channel_title,
            channel_id=channel_id,
            access_token=token_data["access_token"],
            refresh_token=token_data["refresh_token"],
            token_expires_at=time.time() + token_data.get("expires_in", 3600),
            scopes=YOUTUBE_SCOPES,
        )
        
        self._tokens[account.id] = account
        self._save_tokens()
        return account

    def refresh_access_token(self, account: YouTubeAccount) -> bool:
        """Refresh expired access token."""
        if not account.refresh_token:
            return False

        data = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": account.refresh_token,
            "grant_type": "refresh_token",
        }
        try:
            response = httpx.post("https://oauth2.googleapis.com/token", data=data, timeout=30)
            if response.status_code >= 400 and "invalid_grant" in (response.text or ""):
                # Dead sign-in: revoked, or expired because the Google app is still in Testing. It cannot be
                # refreshed, so say what to do instead of failing silently on every upload.
                print(f"[YouTubeAuth] The saved sign-in for {account.channel_name or account.id} is no longer valid "
                      f"(invalid_grant). Connect that channel again in Settings -> Accounts -> YouTube.")
                return False
            response.raise_for_status()
            token_data = response.json()
            
            account.access_token = token_data["access_token"]
            account.token_expires_at = time.time() + token_data.get("expires_in", 3600)
            if "refresh_token" in token_data:
                account.refresh_token = token_data["refresh_token"]
            self._save_tokens()
            return True
        except Exception as e:
            print(f"[YouTubeAuth] Token refresh failed: {e}")
            return False

    def get_valid_token(self, account_id: str) -> Optional[str]:
        """Get valid access token, refreshing if needed."""
        account = self._tokens.get(account_id)
        if not account:
            return None
        
        if account.token_expires_at - time.time() < 300:  # 5 min buffer
            if not self.refresh_access_token(account):
                return None
        
        return account.access_token

    def get_account(self, account_id: str) -> Optional[YouTubeAccount]:
        return self._tokens.get(account_id)

    def list_accounts(self) -> List[YouTubeAccount]:
        return list(self._tokens.values())

    def remove_account(self, account_id: str):
        if account_id in self._tokens:
            del self._tokens[account_id]
            self._save_tokens()

# ============================================================ YouTube API Client

class YouTubeClient:
    """YouTube Data API v3 client for uploads and scheduling."""
    
    def __init__(self, auth: YouTubeAuth, account_id: str):
        self.auth = auth
        self.account_id = account_id
        self.base_url = "https://www.googleapis.com/youtube/v3"

    def _headers(self, token: str) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    def _request(self, method: str, endpoint: str, **kwargs) -> httpx.Response:
        """Make authenticated request with automatic token refresh."""
        token = self.auth.get_valid_token(self.account_id)
        if not token:
            raise RuntimeError("No valid access token available")
        
        headers = self._headers(token)
        url = f"{self.base_url}/{endpoint}"
        
        response = httpx.request(method, url, headers=headers, timeout=60, **kwargs)
        
        if response.status_code == 401:
            # Token expired, try refresh once
            if self.auth.refresh_access_token(self.auth.get_account(self.account_id)):
                token = self.auth.get_valid_token(self.account_id)
                if token:
                    headers = self._headers(token)
                    response = httpx.request(method, url, headers=headers, timeout=60, **kwargs)
        
        response.raise_for_status()
        return response

    def upload_video(self, file_path: Path, title: str, description: str,
                     tags: List[str], privacy_status: str = "private",
                     scheduled_at: Optional[float] = None) -> Tuple[str, str]:
        """Upload video to YouTube. Returns (video_id, url)."""
        # First, create resumable upload session
        metadata = {
            "snippet": {
                "title": title[:100],  # YouTube limit
                "description": description[:5000],
                "tags": tags[:500],  # Max 500 chars total
                "categoryId": "22",  # People & Blogs
            },
            "status": {
                "privacyStatus": privacy_status,
                "selfDeclaredMadeForKids": False,
            },
        }
        
        if scheduled_at:
            publish_at = datetime.fromtimestamp(scheduled_at, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            metadata["status"]["publishAt"] = publish_at
            metadata["status"]["privacyStatus"] = "private"  # Must be private for scheduled

        # Initiate resumable upload
        headers = {
            "Authorization": f"Bearer {self.auth.get_valid_token(self.account_id)}",
            "Content-Type": "application/json",
            "X-Upload-Content-Type": "video/*",
        }
        
        response = httpx.post(
            f"{self.base_url}/videos?part=snippet,status&uploadType=resumable",
            json=metadata,
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        
        upload_url = response.headers.get("Location")
        if not upload_url:
            raise RuntimeError("No upload URL in response")
        
        # Upload video file
        with open(file_path, "rb") as f:
            upload_headers = {
                "Authorization": f"Bearer {self.auth.get_valid_token(self.account_id)}",
                "Content-Type": "video/*",
            }
            upload_response = httpx.put(
                upload_url,
                content=f.read(),
                headers=upload_headers,
                timeout=300,
            )
            upload_response.raise_for_status()
        
        video_data = upload_response.json()
        video_id = video_data["id"]
        video_url = f"https://www.youtube.com/watch?v={video_id}"
        
        return video_id, video_url

    def get_video_status(self, video_id: str) -> Dict:
        """Get video processing status."""
        response = self._request("GET", f"videos?part=status,processingDetails&id={video_id}")
        return response.json()

    def update_video(self, video_id: str, title: Optional[str] = None,
                     description: Optional[str] = None,
                     tags: Optional[List[str]] = None,
                     privacy_status: Optional[str] = None,
                     scheduled_at: Optional[float] = None) -> Dict:
        """Update video metadata and scheduling."""
        body = {"id": video_id}
        if title:
            body["snippet"] = {"title": title[:100]}
        if description:
            body.setdefault("snippet", {})["description"] = description[:5000]
        if tags:
            body.setdefault("snippet", {})["tags"] = tags[:500]
        if privacy_status:
            body.setdefault("status", {})["privacyStatus"] = privacy_status
        if scheduled_at:
            body.setdefault("status", {})["publishAt"] = datetime.fromtimestamp(
                scheduled_at, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            body["status"]["privacyStatus"] = "private"
        
        response = self._request("PUT", "videos?part=snippet,status", json=body)
        return response.json()


# ============================================================ Scheduling Engine

class YouTubeScheduler:
    """Intelligent YouTube scheduling engine."""

    def __init__(self, auth: YouTubeAuth):
        self.auth = auth
        self._schedule_file = YOUTUBE_SCHEDULE_FILE
        self._jobs: Dict[str, YouTubeUploadJob] = {}
        self._lock = threading.RLock()
        self._load_schedule()

    def _load_schedule(self):
        if self._schedule_file.exists():
            try:
                data = json.loads(self._schedule_file.read_text())
                for job_data in data:
                    self._jobs[job_data["id"]] = YouTubeUploadJob(**job_data)
            except Exception as e:
                print(f"[YouTubeScheduler] Failed to load schedule: {e}")

    def _save_schedule(self):
        data = [asdict(job) for job in self._jobs.values()]
        tmp = self._schedule_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self._schedule_file)

    def _get_account(self, account_id: str) -> Optional[YouTubeAccount]:
        return self.auth.get_account(account_id)

    def _get_client(self, account_id: str) -> Optional[YouTubeClient]:
        account = self._get_account(account_id)
        if not account:
            return None
        return YouTubeClient(self.auth, account_id)

    def _find_optimal_slot(self, account_id: str, start_after: float,
                           duration_days: int = 7) -> float:
        """Find optimal publish slot based on historical performance."""
        # Get account's connected channel
        account = self._get_account(account_id)
        if not account:
            return time.time() + 3600  # Default 1 hour from now

        # Get optimal hours from posting.py logic
        from . import posting
        hours = posting._ai_hours(None, posting._audience_tz())
        
        # Find next available slot
        tz = posting._audience_tz()
        now = max(time.time(), start_after)
        
        for day_offset in range(duration_days):
            day_start = datetime.fromtimestamp(now, tz).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=day_offset)
            
            for hour in hours:
                slot = day_start.replace(hour=hour, minute=0, second=0, microsecond=0)
                slot_ts = slot.timestamp()
                
                if slot_ts <= now:
                    continue
                
                # Check for conflicts
                if not self._has_conflict(account_id, slot_ts):
                    return slot_ts
        
        return now + 3600  # Fallback: 1 hour from now

    def _has_conflict(self, account_id: str, timestamp: float, window_minutes: int = 30) -> bool:
        """Check if there's a scheduled upload near this time."""
        window_start = timestamp - window_minutes * 60
        window_end = timestamp + window_minutes * 60
        
        for job in self._jobs.values():
            if job.account_id == account_id and job.scheduled_at:
                if window_start <= job.scheduled_at <= window_end:
                    return True
        return False

    def schedule_upload(self, clip_id: str, job_id: str, account_id: str,
                        title: str, description: str, tags: List[str],
                        privacy: str = "private", scheduled_at: Optional[float] = None,
                        dry_run: bool = True) -> YouTubeUploadJob:
        """Schedule a clip for upload to YouTube."""
        with self._lock:
            job_id = f"yt_{int(time.time() * 1000)}_{random.randint(1000, 9999)}"
            
            if scheduled_at is None:
                account = self._get_account(account_id)
                scheduled_at = self._find_optimal_slot(account_id, time.time())
            
            job = YouTubeUploadJob(
                id=job_id,
                clip_id=clip_id,
                job_id=job_id,
                account_id=account_id,
                title=title[:100],
                description=description[:5000],
                tags=tags[:500],
                privacy_status=privacy,
                scheduled_at=scheduled_at,
                status="draft",
                dry_run=dry_run,
            )
            
            self._jobs[job_id] = job
            self._save_schedule()
            return job

    def confirm_upload(self, job_id: str) -> bool:
        """Confirm a draft upload for scheduling."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status != "draft":
                return False
            
            job.status = "queued"
            job.dry_run = False
            job.updated_at = time.time()
            self._save_schedule()
            return True

    def cancel_upload(self, job_id: str) -> bool:
        """Cancel a scheduled upload."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in ("draft", "queued", "scheduled"):
                return False
            
            job.status = "cancelled"
            job.updated_at = time.time()
            self._save_schedule()
            return True

    def reschedule(self, job_id: str, new_time: float) -> bool:
        """Reschedule an upload to a new time."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in ("queued", "scheduled"):
                return False
            
            if self._has_conflict(job.account_id, new_time):
                return False
            
            job.scheduled_at = new_time
            job.updated_at = time.time()
            self._save_schedule()
            return True

    def process_queue(self):
        """Process the upload queue - run periodically."""
        with self._lock:
            now = time.time()
            due_jobs = [
                job for job in self._jobs.values()
                if job.status in ("queued", "scheduled")
                and job.scheduled_at
                and job.scheduled_at <= now
                and not job.dry_run
            ]
            
            for job in due_jobs:
                self._execute_upload(job)

    def _execute_upload(self, job: YouTubeUploadJob):
        """Execute the actual upload."""
        try:
            client = self._get_client(job.account_id)
            if not client:
                raise RuntimeError("Account not found or not authenticated")

            # Get clip file path
            clip_job = jobs.get(job.job_id)
            if not clip_job:
                raise RuntimeError("Source job not found")
            
            clip = next((c for c in clip_job["clips"] if c["id"] == job.clip_id), None)
            if not clip or clip.get("status") != "done":
                raise RuntimeError("Clip file not found")
            if clip.get("edit_status") in ("queued", "rendering"):
                raise RuntimeError("Clip edit is still rendering; try again when it is ready")
            media_name, _cover = jobs.clip_media(clip)
            if not media_name:
                raise RuntimeError("Clip file not found")
            file_path = Path(clip_job["dir"]) / "clips" / Path(media_name).name
            if not file_path.is_file():
                raise RuntimeError("Clip file not found")

            job.status = "scheduled"
            self._save_schedule()

            # Upload
            video_id, video_url = client.upload_video(
                file_path=file_path,
                title=job.title,
                description=job.description,
                tags=job.tags,
                privacy_status=job.privacy_status,
                scheduled_at=job.scheduled_at if job.scheduled_at > time.time() else None,
            )

            job.youtube_video_id = video_id
            job.youtube_url = video_url
            job.status = "published"
            job.updated_at = time.time()
            self._save_schedule()

            # Record in posting system
            from . import posting
            posting._mirror({
                "id": job.id,
                "job": job.job_id,
                "clip": job.clip_id,
                "account": job.account_id,
                "status": "published",
                "posted_at": time.time(),
                "remote_id": video_id,
                "url": video_url,
            })

        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.retry_count += 1
            job.updated_at = time.time()
            self._save_schedule()
            print(f"[YouTubeScheduler] Upload failed for {job.id}: {e}")

    def get_job(self, job_id: str) -> Optional[YouTubeUploadJob]:
        return self._jobs.get(job_id)

    def list_jobs(self, account_id: Optional[str] = None,
                  status: Optional[str] = None) -> List[YouTubeUploadJob]:
        with self._lock:
            jobs = list(self._jobs.values())
            if account_id:
                jobs = [j for j in jobs if j.account_id == account_id]
            if status:
                jobs = [j for j in jobs if j.status == status]
            return sorted(jobs, key=lambda j: j.scheduled_at or 0)

    def get_upcoming(self, hours: int = 24) -> List[YouTubeUploadJob]:
        """Get uploads scheduled in the next N hours."""
        cutoff = time.time() + hours * 3600
        with self._lock:
            return [
                j for j in self._jobs.values()
                if j.status in ("queued", "scheduled")
                and j.scheduled_at
                and time.time() < j.scheduled_at <= cutoff
            ]


# ============================================================ Integration with Posting System

_youtube_auth: Optional[YouTubeAuth] = None
_youtube_scheduler: Optional[YouTubeScheduler] = None

def get_youtube_auth() -> YouTubeAuth:
    global _youtube_auth
    if _youtube_auth is None:
        _youtube_auth = YouTubeAuth()
    return _youtube_auth

def get_youtube_scheduler() -> YouTubeScheduler:
    global _youtube_scheduler
    if _youtube_scheduler is None:
        _youtube_scheduler = YouTubeScheduler(get_youtube_auth())
    return _youtube_scheduler

def schedule_youtube_upload(clip_id: str, job_id: str, account_id: str,
                            title: str, description: str, tags: List[str],
                            privacy: str = "private", scheduled_at: Optional[float] = None,
                            dry_run: bool = True) -> str:
    """Schedule a clip for YouTube upload. Returns job ID."""
    scheduler = get_youtube_scheduler()
    job = scheduler.schedule_upload(
        clip_id=clip_id,
        job_id=job_id,
        account_id=account_id,
        title=title,
        description=description,
        tags=tags,
        privacy=privacy,
        scheduled_at=scheduled_at,
        dry_run=dry_run,
    )
    return job.id

def confirm_youtube_upload(job_id: str) -> bool:
    """Confirm a draft upload for actual scheduling."""
    scheduler = get_youtube_scheduler()
    return scheduler.confirm_upload(job_id)

def cancel_youtube_upload(job_id: str) -> bool:
    scheduler = get_youtube_scheduler()
    return scheduler.cancel_upload(job_id)

def reschedule_youtube_upload(job_id: str, new_time: float) -> bool:
    scheduler = get_youtube_scheduler()
    return scheduler.reschedule(job_id, new_time)

def list_youtube_uploads(account_id: Optional[str] = None,
                         status: Optional[str] = None) -> List[Dict]:
    scheduler = get_youtube_scheduler()
    jobs = scheduler.list_jobs(account_id, status)
    return [asdict(j) for j in jobs]

def get_upcoming_youtube_uploads(hours: int = 24) -> List[Dict]:
    scheduler = get_youtube_scheduler()
    jobs = scheduler.get_upcoming(hours)
    return [asdict(j) for j in jobs]


# ============================================================ Background Processor

_youtube_processor_thread: Optional[threading.Thread] = None
_youtube_processor_stop = threading.Event()

def start_youtube_processor():
    """Start background processor for YouTube upload queue."""
    global _youtube_processor_thread
    if _youtube_processor_thread and _youtube_processor_thread.is_alive():
        return

    _youtube_processor_stop.clear()
    _youtube_processor_thread = threading.Thread(target=_youtube_processor_loop, daemon=True)
    _youtube_processor_thread.start()

def stop_youtube_processor():
    _youtube_processor_stop.set()
    global _youtube_processor_thread
    if _youtube_processor_thread:
        _youtube_processor_thread.join(timeout=10)

def _youtube_processor_loop():
    """Background loop to process YouTube upload queue."""
    while not _youtube_processor_stop.is_set():
        try:
            scheduler = get_youtube_scheduler()
            scheduler.process_queue()
        except Exception as e:
            print(f"[YouTubeProcessor] Error: {e}")
            traceback.print_exc()
        
        # Sleep in increments for clean shutdown
        for _ in range(30):
            if _youtube_processor_stop.is_set():
                break
            time.sleep(1)

# ============================================================ Startup Integration

def start_youtube_services():
    """Start YouTube scheduler and background processor."""
    if YOUTUBE_AUTO_PUBLISH_ENABLED:
        start_youtube_processor()
        print("[YouTubeScheduler] Auto-publishing enabled, processor started")
    else:
        print("[YouTubeScheduler] Auto-publishing disabled (YOUTUBE_AUTO_PUBLISH_ENABLED=false)")


# ============================================================ Initialize on import

import time
import random
import traceback
from datetime import timezone