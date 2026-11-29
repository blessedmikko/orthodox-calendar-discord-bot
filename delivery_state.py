"""Persistent delivery checkpoints on an isolated GitHub branch.

Only date, hashed destination identity, payload digest and progress are stored.
A write-ahead pending marker prevents automatic resends after uncertain outcomes.
"""
import base64
import hashlib
import json
import os
import re
from urllib.parse import quote

import requests


STATE_BRANCH = "calendar-delivery-state"


class StateError(RuntimeError):
    pass


def digest_json(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def destination_key(guild_id: str, channel_id: str) -> str:
    return hashlib.sha256(f"{guild_id}:{channel_id}".encode()).hexdigest()


def validate_record(record):
    if (
        not isinstance(record, dict) or record.get("version") != 1
        or not isinstance(record.get("digest"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["digest"])
        or type(record.get("total")) is not int or record["total"] < 1
        or type(record.get("next")) is not int
        or not 0 <= record["next"] <= record["total"]
        or type(record.get("pending")) is not bool
        or (record["pending"] and record["next"] >= record["total"])
    ):
        raise StateError("Invalid saved checkpoint; inspect the state branch before posting.")
    return record


class GitHubLedger:
    def __init__(self):
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        token = os.environ.get("GITHUB_TOKEN", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) or not token:
            raise StateError("Missing GitHub repository or token for duplicate protection.")
        self.base = f"https://api.github.com/repos/{repo}"
        self.headers = {"Authorization": f"Bearer {token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28"}
        response = self.request("GET", f"/branches/{STATE_BRANCH}")
        if response.status_code != 200:
            raise StateError(f"State branch unavailable (GitHub HTTP {response.status_code}).")

    def request(self, method, suffix, **kwargs):
        try:
            return requests.request(method, self.base + suffix, headers=self.headers,
                                    timeout=(5, 20), allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise StateError("GitHub checkpoint request failed; not safe to continue.") from None

    def path(self, day, key):
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise StateError("Invalid destination fingerprint.")
        return f"/contents/deliveries/{day.isoformat()}/{key}.json"

    def load(self, day, key):
        response = self.request("GET", self.path(day, key), params={"ref": STATE_BRANCH})
        if response.status_code == 404:
            # Reconfirm the branch still exists; do not mistake lost access for new state.
            if self.request("GET", f"/branches/{STATE_BRANCH}").status_code != 200:
                raise StateError("State branch unavailable while reading a checkpoint.")
            return None, None
        if response.status_code != 200:
            raise StateError(f"Checkpoint read failed (GitHub HTTP {response.status_code}).")
        try:
            body = response.json()
            record = json.loads(base64.b64decode(body["content"]))
            sha = body["sha"]
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
                raise ValueError("Invalid blob SHA")
            return validate_record(record), sha
        except (ValueError, KeyError, TypeError):
            raise StateError("Unreadable delivery checkpoint.") from None

    def save(self, day, key, record, sha):
        validate_record(record)
        data = {"message": f"Checkpoint calendar delivery {day.isoformat()}",
                "branch": STATE_BRANCH,
                "content": base64.b64encode(
                    (json.dumps(record, sort_keys=True) + "\n").encode()
                ).decode("ascii")}
        if sha is not None:
            data["sha"] = sha
        response = self.request("PUT", self.path(day, key), json=data)
        if response.status_code not in (200, 201):
            raise StateError(f"Checkpoint write failed (GitHub HTTP {response.status_code}).")
        try:
            new_sha = response.json()["content"]["sha"]
            if not isinstance(new_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", new_sha):
                raise ValueError("Invalid blob SHA")
            return new_sha
        except (ValueError, TypeError, KeyError):
            raise StateError("Checkpoint write was not confirmed.") from None
