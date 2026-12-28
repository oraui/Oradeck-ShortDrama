"""Generic asynchronous /v1/videos protocol, independent of the configured host."""

from __future__ import annotations

import logging
import asyncio
import re
from typing import Any, Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from services.platform.call_errors import platform_error_text, response_error_body
from services.platform.http_contract import check_upstream_response, public_task_error
from pydantic import BaseModel, Field, ValidationError

from services.video.base import BaseVideoGenerator, VideoProviderError, VideoRequestNotFound
from services.video.capabilities import capabilities_for_config, validate_selection
from services.video.content import prepare_video_content, render_reference_prompt
from services.video.provider_http import network_error_detail, public_provider_error, request_id
from services.video.public_media import PublicMediaResolver, public_media_url
from utils.enums import TaskStatusEnum
from utils.messages import localized_message


logger = logging.getLogger(__name__)


class VideoOutput(BaseModel):
    url: str | None = None
    last_frame_url: str | None = None
    duration: float | None = None
    usage: dict | None = None


class VideoTask(BaseModel):
    id: str = Field(min_length=1)
    status: Literal["queued", "in_progress", "completed", "failed", "cancelled", "canceled", "expired"]
    progress: int = Field(default=0, ge=0, le=100)
    metadata: VideoOutput | None = None


def _normalize_task_error(raw: Any, *, secret: str = "", trace: str | None = None) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned or None
    if isinstance(raw, dict):
        return platform_error_text({"error": raw}, secret=secret, request_id=trace)
    return None


def _endpoint(base_url: str, task_id: str | None = None) -> str:
    root = base_url.rstrip("/")
    if root.endswith("/v1/videos"):
        url = root
    elif root.endswith("/v1"):
        url = f"{root}/videos"
    else:
        url = f"{root}/v1/videos"
    return f"{url}/{quote(task_id, safe='')}" if task_id is not None else url


class UnifiedVideoGenerator(BaseVideoGenerator):
    """Translate shared video inputs without exposing service-specific details."""

    async def _request(self, method: str, task_id: str | None = None, payload: dict | None = None, *, refresh=False, billing_video_id=None) -> dict:
        submitting = method == "POST"
        platform_call = None
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        if getattr(self.config, "group_id", None):
            headers["X-Cat-Group-Id"] = str(self.config.group_id)
        if submitting and self.config.api_protocol == "novelvids" and billing_video_id is not None:
            from services.billing.platform import begin_platform_call
            from services.ai_task_executor import current_task_id
            platform_call = await begin_platform_call(self.config, billing_type="video", video_id=billing_video_id,
                task_id=current_task_id.get(), request_key=payload["request_id"])
            headers["Idempotency-Key"] = str(platform_call.request_key)
        from services.remake.capacity_transport import PlatformCapacityTransport
        transport = {"transport": PlatformCapacityTransport()} if self.config.api_protocol == "novelvids" else {}
        endpoint = _endpoint(self.config.base_url, task_id)
        async with httpx.AsyncClient(timeout=600, **transport) as client:
            try:
                response = await client.request(method, endpoint,
                    headers=headers,
                    **({"params":{"refresh":"true"}} if refresh else {}),
                    **({"json": payload} if payload is not None else {}))
            except httpx.HTTPError as exc:
                not_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                logger.warning("video_api_network_error operation=%s error_type=%s", method, type(exc).__name__)
                raise VideoProviderError(
                    localized_message('视频接口网络请求失败') + '：'
                    + network_error_detail(exc, secrets=(self.config.api_key,)),
                    submission_uncertain=submitting and not not_sent,
                ) from None
        logger.info("video_api_response operation=%s status=%s request_id=%s", method, response.status_code, request_id(response) or "-")
        try:
            data = response.json()
        except ValueError:
            data = None
        platform = self.config.api_protocol == "novelvids"
        error = data.get("error") if isinstance(data, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        # A rejected submission can carry a trace header even though no job was created.
        _timeout_codes = {"gateway_timeout", "upstream_timeout", "request_timeout"}
        _unaccepted_client_statuses = {400, 401, 402, 403, 404, 413, 415, 422, 429}
        if platform and submitting and (
            response.status_code in _unaccepted_client_statuses
            or (
                response.status_code == 502
                and isinstance(code, str)
                and code.strip()
                and code.strip().lower() not in _timeout_codes
            )
        ):
            if platform_call:
                from services.billing.platform import reject_unaccepted_call
                await reject_unaccepted_call(platform_call)
            trace_rejected = response.headers.get("x-cat-request-id") or request_id(response)
            raw_msg = str(error.get("message") or "").strip() if isinstance(error, dict) else ""
            is_opaque_trace = bool(raw_msg) and raw_msg.lower().startswith("internal-trace")
            detail_rejected = (
                platform_error_text(
                    response_error_body(response),
                    secret=self.config.api_key,
                    status=response.status_code,
                    request_id=trace_rejected,
                )
                if raw_msg and not is_opaque_trace
                else localized_message("视频提交失败，平台未创建任务，请稍后重试。")
                if response.status_code == 502
                else platform_error_text(
                    response_error_body(response),
                    secret=self.config.api_key,
                    status=response.status_code,
                    request_id=trace_rejected,
                )
            )
            raise VideoProviderError(detail_rejected, status_code=response.status_code, submission_uncertain=False)
        if platform_call:
            from services.billing.platform import capture_platform_response
            await capture_platform_response(platform_call, response)
        if platform and not submitting and response.status_code == 404 and (task_id or "").startswith("req-"):
            failure = VideoRequestNotFound if code == "video_not_found" else VideoProviderError
            raise failure(localized_message("暂未查到原视频请求，后台将继续核对，请勿重新生成。"), status_code=404)
        check_upstream_response(response)
        trace = (response.headers.get("x-cat-request-id") if platform else None) or request_id(response)
        if platform and not trace and isinstance(data, dict):
            trace = data.get("id")
        if platform and (response.status_code >= 400 or isinstance(data, dict)
                         and (data.get("error") or data.get("status") in {"failed", "cancelled", "canceled", "expired"})):
            if response.status_code < 400 and isinstance(data, dict) and not data.get("error") and data.get("billing_status") == "review":
                return {**data, "error": None}
            message = platform_error_text(
                response_error_body(response),
                secret=self.config.api_key,
                status=response.status_code if response.status_code >= 400 else None,
                request_id=trace,
            )
            if response.status_code >= 400:
                raise VideoProviderError(message, status_code=response.status_code,
                    submission_uncertain=submitting and (response.status_code >= 500 or response.status_code == 408))
            return {**data, "error": message}
        if response.status_code >= 400:
            raise VideoProviderError(public_provider_error(data, status_code=response.status_code,
                transport_request_id=trace, secrets=(self.config.api_key,), trusted_details=platform),
                submission_uncertain=submitting and (response.status_code >= 500 or response.status_code == 408),
                status_code=response.status_code)
        if not isinstance(data, dict):
            raise VideoProviderError(localized_message('视频接口返回了无效响应'), submission_uncertain=submitting)
        nested_meta_error = (data.get("metadata") or {}).get("error") if isinstance(data.get("metadata"), dict) else None
        if data.get("error") or nested_meta_error:
            error_source = data if data.get("error") else {**data, "error": nested_meta_error}
            data = {**data, "error": public_task_error(error_source, public_provider_error(error_source, status_code=response.status_code,
                transport_request_id=trace, secrets=(self.config.api_key,), trusted_details=platform))}
        return data

    async def submit(self, prompt: str, negative_prompt: str = "", subjects: list[dict[str, Any]] | None = None,
        duration: float = 6.0, aspect_ratio: str = "16:9", **kwargs) -> str:
        if self.config.api_protocol == "unified_video":
            raise VideoProviderError(localized_message("通用视频接口已停用，请使用火山方舟协议"))
        mode = kwargs.get("generation_mode", "reference")
        caps = capabilities_for_config(self.config)
        selection = validate_selection(caps,
            generation_mode=mode, resolution=kwargs.get("resolution"), aspect_ratio=aspect_ratio,
            duration=duration, output_format=kwargs.get("output_format"), generate_audio=kwargs.get("generate_audio"),
            return_last_frame=kwargs.get("return_last_frame"))
        images = kwargs.get("reference_images") or []
        videos = kwargs.get("reference_videos") or []
        if not caps.supports_audio:
            # Old editor drafts can contain generated voice bindings even on silent channels.
            # Strip only that managed section; retain dialogue and acting instructions.
            from services.storyboard.direction_sources import visual_prompt
            prompt = visual_prompt(prompt)
        prepared = prepare_video_content(prompt=prompt, subjects=subjects, generation_mode=mode,
            max_reference_images=caps.max_reference_images, first_frame_url=kwargs.get("first_frame_url"),
            last_frame_url=kwargs.get("last_frame_url"), reference_images=images,
            reference_videos=videos, reference_audios=kwargs.get("reference_audios") or [],
            describe_subjects_once=caps.max_prompt_characters is not None or self.config.video_model_type=='muse_video')
        rendered_prompt = render_reference_prompt(prepared, images, videos, kwargs.get("reference_video_names") or [])
        if self.config.api_protocol == "novelvids":
            # Legacy directing drafts contain labels such as {{Image 1}}.
            # The platform reserves these braces, and the label may not match the upload order.
            rendered_prompt = re.sub(r"\{\{([^{}]*)\}\}", lambda match: match[1].strip(), rendered_prompt)
        if self.config.video_model_type=='muse_video':
            from services.storyboard.muse_contract import validate_wire, validate_media_tokens
            try:
                from prompts.video_optimizer import asset_markers
                bound={'@{'+subject['name']+'}' for subject in subjects or []}
                if asset_markers(prompt)-bound:
                    raise ValueError('Muse 最终请求含未绑定资产或人物占位，本地已拦截，未提交生成')
                all_asset_images={image for subject in subjects or [] for image in subject.get('images',[])}
                if (not images and len(all_asset_images)>caps.max_reference_images
                        or prepared.reference_image_count>caps.max_reference_images):
                    raise ValueError('Muse 仅允许一张参考图，请使用完整场景画面或多图模型；本地已拦截，未提交生成')
                # Subject rendering may turn unknown @image2 into plain image2;
                # validate original numeric references before that conversion.
                validate_media_tokens(prompt,prepared.reference_image_count)
                validate_wire(rendered_prompt,prepared.reference_image_count)
            except ValueError as error:
                raise VideoProviderError(str(error)) from None
            if prepared.reference_audio_count or prepared.reference_video_count:
                raise VideoProviderError('Muse 当前通道不支持音频或视频参考，本地已拦截，未提交生成')
        if caps.max_prompt_characters and len(rendered_prompt) > caps.max_prompt_characters:
            raise VideoProviderError(
                f'最终视频提示词共 {len(rendered_prompt)} 字符（含资产设定与运镜接戏约束），'
                f'当前模型上限 {caps.max_prompt_characters} 字符，超出 {len(rendered_prompt) - caps.max_prompt_characters} 字符。'
                '本次已在本地拦截，未提交生成；请精简重复的画面描述或将内容拆为更多分镜，保留对白、首尾动作和人物状态。')
        logger.info('video_prompt_budget source=%d submitted=%d limit=%s', len(prompt), len(rendered_prompt), caps.max_prompt_characters)
        resolver = PublicMediaResolver(team_id=kwargs.get("team_id", self.config.team_id), model_config=self.config)
        references = []
        self.image_transfers = []
        for item in prepared.items[1:]:
            kind = item["type"].removesuffix("_url")
            source = item[item['type']]['url']
            if kind == 'image' and self.config.video_model_type in {'grok_imagine_video_1_5','muse_video'}:
                from services.video.image_transfer import prepare_grok_image
                transfer = await asyncio.to_thread(prepare_grok_image, source, caps.reference_image_formats)
                if transfer:
                    source = transfer.source
                    self.image_transfers.append({'image_index': sum(r['type'] == 'image' for r in references) + 1,
                        **transfer.evidence()})
                if self.config.video_model_type=='muse_video' and source.startswith(('data:','/media/')):
                    from services.oss.studio_client import open_source
                    with open_source(source) as (_, stream):
                        size = stream.seek(0,2)
                    if size > caps.reference_image_max_size_mb*1024*1024:
                        raise VideoProviderError(f'Muse 参考图片超过 {caps.reference_image_max_size_mb} MB，原图未改写；请导出较小完整场景图后再提交')
            references.append({"type": kind,
                "role": item["role"] if item["role"] in {"first_frame", "last_frame"} else "reference",
                "url": await resolver.resolve(source)})
        payload = {"model": self.config.model, "prompt": rendered_prompt,
            "duration": selection.duration, "aspect_ratio": selection.aspect_ratio,
            "resolution": selection.resolution, "output_format": selection.output_format, "watermark": False}
        if references:
            payload["references"] = references
        logger.info("video_api_submit images=%d videos=%d audios=%d duration=%d resolution=%s",
            prepared.reference_image_count, prepared.reference_video_count, prepared.reference_audio_count,
            selection.duration, selection.resolution)
        platform_key = None
        if self.config.api_protocol == "novelvids":
            platform_key = str(kwargs.get("platform_request_key") or uuid4())
            payload.update(request_id=platform_key, generate_audio=selection.generate_audio,
                           return_last_frame=selection.return_last_frame)
        try:
            data = await self._request("POST", payload=payload, billing_video_id=kwargs.get("billing_video_id"))
        except VideoProviderError as exc:
            if platform_key and exc.submission_uncertain:
                # Keep the original POST failure while reconciling by the same key.
                # Returning only req-... used to discard the sole useful diagnostic.
                self.submission_diagnostic = {'submission_uncertain': True,
                    'submission_error': str(exc), 'submission_http_status': exc.status_code}
                return "req-" + platform_key
            raise
        if data.get("error"):
            raise VideoProviderError(data["error"])
        task_id = data.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise VideoProviderError(localized_message('视频接口未返回任务 ID'), submission_uncertain=True)
        return task_id.strip()

    async def query(self, external_task_id: str, *, refresh=False) -> dict[str, Any]:
        data = await self._request("GET", task_id=external_task_id, refresh=refresh)
        try:
            task = VideoTask.model_validate(data)
        except ValidationError:
            raise VideoProviderError(localized_message('视频接口返回了无效任务状态')) from None
        if task.status == "completed":
            if not task.metadata or not task.metadata.url:
                raise VideoProviderError(localized_message('视频任务已完成但未返回成片地址'))
            url = public_media_url(task.metadata.url)
            exclude = {"url"} if self.config.api_protocol == "novelvids" else {"url","last_frame_url"}
            return self._build_result(TaskStatusEnum.completed, progress=100, url=url,
                                      **({'platform_submission_review': False, 'submission_uncertain': False, 'error': None} if self.config.api_protocol == 'novelvids' else {}),
                                      **task.metadata.model_dump(exclude_none=True,exclude=exclude))
        if task.status in {"failed", "cancelled", "canceled", "expired"}:
            platform = self.config.api_protocol == 'novelvids'
            review = platform and data.get('billing_status') == 'review'
            trace = data.get('id') if platform else None
            cancelled = task.status in {"cancelled", "canceled"}
            message = _normalize_task_error(data.get("error"), secret=self.config.api_key, trace=task.id)
            if not message and isinstance(data.get("metadata"), dict):
                message = _normalize_task_error(data["metadata"].get("error"), secret=self.config.api_key, trace=task.id)
            if review:
                message = public_provider_error({'error': {'code': 'PlatformSubmissionReview',
                    'message': '模型平台未能确认视频提交，费用待核对。请勿重复生成。'}},
                    transport_request_id=trace, secrets=(self.config.api_key,), trusted_details=True)
            elif not message:
                if cancelled:
                    message = localized_message('生成任务已取消')
                else:
                    message = public_provider_error({'error': {'code': 'PlatformVideoFailedWithoutDetails',
                        'message': '模型平台报告视频失败，但没有返回具体原因。请凭请求编号向模型平台核对。'}},
                        transport_request_id=trace, secrets=(self.config.api_key,), trusted_details=True)
            return self._build_result(TaskStatusEnum.cancelled if cancelled else TaskStatusEnum.failed, error=message,
                **({'platform_submission_review': review, 'platform_request_id': trace,
                    'platform_billing_status': data.get('billing_status'), 'submission_uncertain': review} if platform else {}))
        status = TaskStatusEnum.queued if task.status == "queued" else TaskStatusEnum.running
        return self._build_result(status, progress=task.progress, platform_submission_review=False)
