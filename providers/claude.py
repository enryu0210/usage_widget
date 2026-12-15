"""Claude 잔여 사용량 조회 모듈.

Claude Code CLI가 로컬에 저장한 OAuth 토큰(~/.claude/.credentials.json)을 읽어
Anthropic OAuth 사용량 엔드포인트에서 5시간 세션 및 7일 주간 잔여율을 가져온다.
"""

from __future__ import annotations

import json
import os
import pathlib
import time
import urllib.error

from .base import ProviderStatus, QuotaMetric, format_reset, http_json, is_transient

# Claude Code CLI 의 공개 OAuth 클라이언트 ID (비밀값이 아니라 앱 식별자).
CLAUDE_CODE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
# Claude Code 버전에 따라 토큰 발급처가 다르므로 신규 → 구 주소 순서로 시도한다.
TOKEN_URLS = (
    "https://platform.claude.com/v1/oauth/token",
    "https://console.anthropic.com/v1/oauth/token",
)
# Cloudflare 가 기본 Python-urllib UA 를 차단(403 error 1010)하므로 CLI UA 를 쓴다.
USER_AGENT = "claude-code/2.0.0"
# 서버 `limits` 배열의 kind → (설정 키, 라벨).
# 키를 예전 응답 키(five_hour/seven_day)와 똑같이 둬야 사용자가 ⚙ 에서 바꿔둔 표시 설정이 그대로 이어진다.
LIMIT_KINDS = {
    "session": ("five_hour", "5시간 세션 잔여"),
    "weekly_all": ("seven_day", "7일 주간 잔여"),
}
# `limits` 가 없는 응답(구버전 서버·다른 요금제)용 예전 형식: (응답 키, 라벨, 세부 행 여부).
LEGACY_WINDOWS = (
    ("five_hour", "5시간 세션 잔여", False),
    ("seven_day", "7일 주간 잔여", False),
    ("seven_day_sonnet", "7일 Sonnet 잔여", True),
    ("seven_day_opus", "7일 Opus 잔여", True),
)


def _remaining(used: float) -> float:
    """사용률(0~100)을 잔여율로 바꾼다. 서버 값이 범위를 살짝 벗어나도 막대가 깨지지 않게 자른다."""
    return max(0.0, min(100.0, 100.0 - float(used)))


def _scope_name(scope: object) -> str:
    """모델별(scoped) 한도 행이 무엇(예: Fable)에 대한 것인지 서버가 준 표시 이름을 꺼낸다."""
    # ponytail: PRO 계정은 scope 가 늘 null 이라 실제 모양을 아직 못 봤다(2026-12-15).
    # Claude Code 의 스키마 설명("a model or a surface, with the server's display label")만 보고
    # 흔한 필드명을 차례로 시도한다. Max 계정 응답을 보면 정확한 필드 하나로 줄일 것.
    if isinstance(scope, str):
        return scope
    if isinstance(scope, dict):
        for field in ("display_label", "label", "display_name", "name", "model", "surface", "id"):
            if scope.get(field):
                return str(scope[field])
    return ""


def _limit_metrics(limits: list) -> list[QuotaMetric]:
    """새 응답 형식 `limits` 배열을 행으로 만든다.

    Claude Code 도 이 배열로 /usage 를 그리며, 스키마 설명에 "행은 kind 로 분류하고 라벨로 분류하지 말 것"
    이라고 적혀 있다. Fable 같은 모델별 주간 한도(Max 요금제)는 kind 'weekly_scoped' 행으로 온다.
    """
    metrics: list[QuotaMetric] = []
    for row in limits:
        if not isinstance(row, dict) or row.get("percent") is None:
            continue
        kind = str(row.get("kind") or "")
        used = row.get("percent_precise")
        used = row["percent"] if used is None else used
        reset = format_reset(row.get("resets_at"))

        if kind in LIMIT_KINDS:
            key, label = LIMIT_KINDS[kind]
            metrics.append(QuotaMetric(label, _remaining(used), reset, key=f"claude.{key}"))
            continue

        # 그 밖의 행(모델·서비스별 한도)은 어떤 게 올지 모르므로 세부 행(기본 숨김)으로 둔다.
        name = _scope_name(row.get("scope")) or kind or "기타"
        period = "7일 " if row.get("group") == "weekly" else ""
        slug = name.lower().replace(" ", "_")
        metrics.append(
            QuotaMetric(
                f"{period}{name} 잔여", _remaining(used), reset,
                key=f"claude.{kind}.{slug}", detail=True,
            )
        )
    return metrics


def _legacy_metrics(usage: dict) -> list[QuotaMetric]:
    """`limits` 가 없을 때 예전 키(five_hour, seven_day, ...)로 행을 만든다."""
    metrics: list[QuotaMetric] = []
    for key, label, detail in LEGACY_WINDOWS:
        win = usage.get(key)
        if isinstance(win, dict) and win.get("utilization") is not None:
            metrics.append(
                QuotaMetric(
                    label, _remaining(win["utilization"]), format_reset(win.get("resets_at")),
                    key=f"claude.{key}", detail=detail,
                )
            )
    return metrics


def _refresh_access_token(cred_path: pathlib.Path, raw: dict, oauth: dict) -> str:
    """만료된 access token 을 refresh token 으로 갱신하고 credentials 파일에 되써 넣는다.

    PC 를 재부팅하면 Claude Code 가 실행되기 전까지 아무도 토큰을 갱신하지 않아 위젯이 401 을 받는다.
    refresh token 은 갱신할 때마다 새 값으로 교체(rotation)되므로, 새 값을 파일에 저장하지 않으면
    Claude Code 쪽이 옛 refresh token 을 들고 있다가 로그아웃된다. 그래서 반드시 되써 넣는다.
    """
    body = json.dumps(
        {
            "grant_type": "refresh_token",
            "refresh_token": oauth["refreshToken"],
            "client_id": CLAUDE_CODE_CLIENT_ID,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}

    last_error: Exception | None = None
    for url in TOKEN_URLS:
        try:
            tok = http_json(url, method="POST", headers=headers, data=body, retries=0)
            break
        except urllib.error.HTTPError as e:
            # 404/403 은 주소 문제일 수 있어 다음 주소로 넘어가고, 400/401 은 토큰 자체가 무효라 바로 중단한다.
            if e.code in (400, 401):
                raise
            last_error = e
    else:
        raise last_error or RuntimeError("토큰 갱신 실패")

    oauth["accessToken"] = tok["access_token"]
    if tok.get("refresh_token"):
        oauth["refreshToken"] = tok["refresh_token"]
    if tok.get("expires_in"):
        oauth["expiresAt"] = int(time.time() * 1000) + int(tok["expires_in"]) * 1000

    # 쓰는 도중 죽어도 Claude Code 인증 파일이 반쯤 깨진 상태로 남지 않도록 임시 파일 → 교체로 원자적 저장.
    tmp_path = cred_path.with_suffix(".widget-tmp")
    tmp_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    os.replace(tmp_path, cred_path)
    return oauth["accessToken"]


def fetch_claude(cred_path: pathlib.Path | None = None) -> ProviderStatus:
    """Claude Code 로컬 OAuth 토큰으로 5시간/7일 잔여 사용량을 조회한다."""
    cred_path = cred_path or pathlib.Path.home() / ".claude" / ".credentials.json"
    if not cred_path.exists():
        return ProviderStatus("Claude", False, error="계정 미연동 (.claude 인증 없음)")

    try:
        raw = json.loads(cred_path.read_text(encoding="utf-8"))
        oauth = raw.get("claudeAiOauth") or {}
        token = oauth.get("accessToken")
        if not token:
            return ProviderStatus("Claude", False, error="토큰 없음 (로그인 필요)")

        # 만료 1분 전부터 미리 갱신한다. Claude Code 가 켜져 있으면 스스로 먼저 갱신하므로 여기까지 오지 않는다.
        expires_at_ms = oauth.get("expiresAt") or 0
        if oauth.get("refreshToken") and expires_at_ms and expires_at_ms <= (time.time() + 60) * 1000:
            token = _refresh_access_token(cred_path, raw, oauth)

        plan = str(oauth.get("subscriptionType") or "Claude").upper()
        usage = http_json(
            "https://api.anthropic.com/api/oauth/usage",
            headers={
                "Authorization": f"Bearer {token}",
                # OAuth 토큰으로 사용량 API에 접근하기 위해 필수 요구되는 베타 헤더
                "anthropic-beta": "oauth-2025-04-20",
                "User-Agent": USER_AGENT,
            },
        )

        # 2026-12 서버는 `limits` 배열(서버가 정한 순서·분류)을 함께 준다. 모델별 한도는 여기에만 나오므로 우선 쓴다.
        limits = usage.get("limits")
        if isinstance(limits, list) and limits:
            metrics = _limit_metrics(limits)
        else:
            metrics = _legacy_metrics(usage)

        return ProviderStatus("Claude", True, plan=plan, metrics=metrics)
    except urllib.error.HTTPError as e:
        return ProviderStatus(
            "Claude", False, error=f"API 오류 ({e.code}) - 재로그인 필요", transient=is_transient(e)
        )
    except Exception as e:
        return ProviderStatus("Claude", False, error=f"조회 실패: {e}", transient=is_transient(e))
