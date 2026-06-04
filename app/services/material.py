import base64
import os
import random
import threading
import time
from typing import List
from urllib.parse import urlencode

import requests
from loguru import logger
from moviepy.video.io.VideoFileClip import VideoFileClip

from app.config import config
from app.models.schema import MaterialInfo, VideoAspect, VideoConcatMode
from app.utils import utils

# Thread-safe counter for API key rotation
_api_key_counter = 0
_api_key_lock = threading.Lock()


def _get_tls_verify() -> bool:
    # 默认开启 TLS 证书校验，防止素材搜索和下载过程被中间人篡改。
    # 仅在企业代理、自签证书等明确需要的场景下，允许用户通过
    # `config.toml` 显式设置 `tls_verify = false` 临时关闭。
    tls_verify = config.app.get("tls_verify", True)
    if isinstance(tls_verify, str):
        tls_verify = tls_verify.strip().lower() not in ("0", "false", "no", "off")

    if not tls_verify:
        logger.warning(
            "TLS certificate verification is disabled by config.app.tls_verify=false. "
            "Only use this in trusted proxy environments."
        )

    return bool(tls_verify)


def get_api_key(cfg_key: str):
    api_keys = config.app.get(cfg_key)
    if not api_keys:
        raise ValueError(
            f"\n\n##### {cfg_key} is not set #####\n\nPlease set it in the config.toml file: {config.config_file}\n\n"
            f"{utils.to_json(config.app)}"
        )

    # if only one key is provided, return it
    if isinstance(api_keys, str):
        return api_keys

    global _api_key_counter
    with _api_key_lock:
        _api_key_counter += 1
        return api_keys[_api_key_counter % len(api_keys)]


def search_videos_pexels(
    search_term: str,
    minimum_duration: int,
    video_aspect: VideoAspect = VideoAspect.portrait,
) -> List[MaterialInfo]:
    aspect = VideoAspect(video_aspect)
    video_orientation = aspect.name
    video_width, video_height = aspect.to_resolution()
    api_key = get_api_key("pexels_api_keys")
    headers = {
        "Authorization": api_key,
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36",
    }
    # Build URL
    params = {"query": search_term, "per_page": 20, "orientation": video_orientation}
    query_url = f"https://api.pexels.com/videos/search?{urlencode(params)}"
    logger.info(f"searching videos: {query_url}, with proxies: {config.proxy}")

    try:
        r = requests.get(
            query_url,
            headers=headers,
            proxies=config.proxy,
            verify=_get_tls_verify(),
            timeout=(30, 60),
        )
        response = r.json()
        video_items = []
        if "videos" not in response:
            logger.error(f"search videos failed: {response}")
            return video_items
        videos = response["videos"]
        # loop through each video in the result
        for v in videos:
            duration = v["duration"]
            # check if video has desired minimum duration
            if duration < minimum_duration:
                continue
            video_files = v["video_files"]
            # loop through each url to determine the best quality
            for video in video_files:
                w = int(video["width"])
                h = int(video["height"])
                if w == video_width and h == video_height:
                    item = MaterialInfo()
                    item.provider = "pexels"
                    item.url = video["link"]
                    item.duration = duration
                    video_items.append(item)
                    break
        return video_items
    except Exception as e:
        logger.error(f"search videos failed: {str(e)}")

    return []


def search_videos_pixabay(
    search_term: str,
    minimum_duration: int,
    video_aspect: VideoAspect = VideoAspect.portrait,
) -> List[MaterialInfo]:
    aspect = VideoAspect(video_aspect)

    video_width, video_height = aspect.to_resolution()

    api_key = get_api_key("pixabay_api_keys")
    # Build URL
    params = {
        "q": search_term,
        "video_type": "all",  # Accepted values: "all", "film", "animation"
        "per_page": 50,
        "key": api_key,
    }
    query_url = f"https://pixabay.com/api/videos/?{urlencode(params)}"
    logger.info(f"searching videos: {query_url}, with proxies: {config.proxy}")

    try:
        r = requests.get(
            query_url, proxies=config.proxy, verify=_get_tls_verify(), timeout=(30, 60)
        )
        response = r.json()
        video_items = []
        if "hits" not in response:
            logger.error(f"search videos failed: {response}")
            return video_items
        videos = response["hits"]
        # loop through each video in the result
        for v in videos:
            duration = v["duration"]
            # check if video has desired minimum duration
            if duration < minimum_duration:
                continue
            video_files = v["videos"]
            # loop through each url to determine the best quality
            for video_type in video_files:
                video = video_files[video_type]
                w = int(video["width"])
                # h = int(video["height"])
                if w >= video_width:
                    item = MaterialInfo()
                    item.provider = "pixabay"
                    item.url = video["url"]
                    item.duration = duration
                    video_items.append(item)
                    break
        return video_items
    except Exception as e:
        logger.error(f"search videos failed: {str(e)}")

    return []


def save_video(video_url: str, save_dir: str = "") -> str:
    if not save_dir:
        save_dir = utils.storage_dir("cache_videos")

    if not os.path.exists(save_dir):
        os.makedirs(save_dir)

    url_without_query = video_url.split("?")[0]
    url_hash = utils.md5(url_without_query)
    video_id = f"vid-{url_hash}"
    video_path = f"{save_dir}/{video_id}.mp4"

    # if video already exists, return the path
    if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
        logger.info(f"video already exists: {video_path}")
        return video_path

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
    }

    # if video does not exist, download it
    with open(video_path, "wb") as f:
        f.write(
            requests.get(
                video_url,
                headers=headers,
                proxies=config.proxy,
                verify=_get_tls_verify(),
                timeout=(60, 240),
            ).content
        )

    if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
        clip = None
        try:
            clip = VideoFileClip(video_path)
            duration = clip.duration
            fps = clip.fps
            if duration > 0 and fps > 0:
                return video_path
        except Exception as e:
            logger.warning(f"invalid video file: {video_path} => {str(e)}")
            try:
                os.remove(video_path)
            except Exception as remove_error:
                logger.warning(
                    f"failed to remove invalid video file: {video_path}, error: {str(remove_error)}"
                )
        finally:
            if clip is not None:
                try:
                    clip.close()
                except Exception as close_error:
                    logger.warning(
                        f"failed to close video clip: {video_path}, error: {str(close_error)}"
                    )
    return ""


def download_videos(
    task_id: str,
    search_terms: List[str],
    source: str = "pexels",
    video_aspect: VideoAspect = VideoAspect.portrait,
    video_contact_mode: VideoConcatMode = VideoConcatMode.random,
    audio_duration: float = 0.0,
    max_clip_duration: int = 5,
) -> List[str]:
    valid_video_items = []
    valid_video_urls = []
    found_duration = 0.0
    search_videos = search_videos_pexels
    if source == "pixabay":
        search_videos = search_videos_pixabay

    for search_term in search_terms:
        video_items = search_videos(
            search_term=search_term,
            minimum_duration=max_clip_duration,
            video_aspect=video_aspect,
        )
        logger.info(f"found {len(video_items)} videos for '{search_term}'")

        for item in video_items:
            if item.url not in valid_video_urls:
                valid_video_items.append(item)
                valid_video_urls.append(item.url)
                found_duration += item.duration

    logger.info(
        f"found total videos: {len(valid_video_items)}, required duration: {audio_duration} seconds, found duration: {found_duration} seconds"
    )
    video_paths = []

    material_directory = config.app.get("material_directory", "").strip()
    if material_directory == "task":
        material_directory = utils.task_dir(task_id)
    elif material_directory and not os.path.isdir(material_directory):
        material_directory = ""

    concat_mode_value = getattr(video_contact_mode, "value", video_contact_mode)
    if concat_mode_value == VideoConcatMode.random.value:
        random.shuffle(valid_video_items)

    total_duration = 0.0
    for item in valid_video_items:
        try:
            logger.info(f"downloading video: {item.url}")
            saved_video_path = save_video(
                video_url=item.url, save_dir=material_directory
            )
            if saved_video_path:
                logger.info(f"video saved: {saved_video_path}")
                video_paths.append(saved_video_path)
                seconds = min(max_clip_duration, item.duration)
                total_duration += seconds
                if total_duration > audio_duration:
                    logger.info(
                        f"total duration of downloaded videos: {total_duration} seconds, skip downloading more"
                    )
                    break
        except Exception as e:
            logger.error(f"failed to download video: {utils.to_json(item)} => {str(e)}")
    logger.success(f"downloaded {len(video_paths)} videos")
    return video_paths


def _poll_openrouter_generation(
    generation_id: str,
    poll_url: str,
    headers: dict,
    max_polls: int = 60,
    poll_interval: int = 10,
) -> dict:
    """Poll an async video generation until completed or failed."""
    for attempt in range(max_polls):
        time.sleep(poll_interval)
        try:
            r = requests.get(
                f"{poll_url}/{generation_id}",
                headers=headers,
                proxies=config.proxy,
                verify=_get_tls_verify(),
                timeout=(30, 60),
            )
            r.raise_for_status()
            result = r.json()
        except Exception as e:
            logger.warning(f"polling attempt {attempt + 1} failed: {str(e)}")
            continue

        status = result.get("status", "")
        if status in ("failed", "error"):
            raise RuntimeError(f"video generation failed: {result}")
        if status == "completed" or ("data" in result and not status):
            return result
        logger.debug(f"generation {generation_id} status: {status or 'pending'} (attempt {attempt + 1}/{max_polls})")

    raise TimeoutError(f"video generation timed out after {max_polls * poll_interval}s")


def _extract_video_from_response(result: dict) -> tuple:
    """Return (video_url, video_b64) from various API response formats."""
    video_url = None
    video_b64 = None

    data = result.get("data")
    if data and isinstance(data, list) and data:
        item = data[0]
        video_url = item.get("url") or item.get("video_url")
        video_b64 = item.get("b64_json") or item.get("video_base64")
    elif "url" in result:
        video_url = result["url"]
    elif "video_url" in result:
        video_url = result["video_url"]

    return video_url, video_b64


def _try_post(url, headers, payload):
    """POST helper that returns (response_obj | None, error_str | None)."""
    try:
        r = requests.post(
            url,
            headers=headers,
            json=payload,
            proxies=config.proxy,
            verify=_get_tls_verify(),
            timeout=(30, 300),
        )
        return r, None
    except Exception as e:
        return None, str(e)


def _extract_video_from_chat_response(result: dict) -> tuple:
    """
    Extract (video_url, video_b64) from an OpenAI-compatible chat completions response.
    Some video models embed a URL or base64 data in the message content.
    """
    video_url = None
    video_b64 = None

    choices = result.get("choices") or []
    if choices:
        msg = (choices[0].get("message") or {}).get("content", "")
        if isinstance(msg, str):
            # URL on its own line, or inside a markdown link/code block
            import re as _re
            url_match = _re.search(r'https?://\S+\.mp4\S*', msg)
            if url_match:
                video_url = url_match.group(0).rstrip("\"'")
        elif isinstance(msg, list):
            for part in msg:
                if isinstance(part, dict):
                    video_url = video_url or part.get("video_url") or part.get("url")
                    video_b64 = video_b64 or part.get("b64_json") or part.get("video_base64")

    return video_url, video_b64


def _call_openrouter_video_api(
    api_key: str,
    base_url: str,
    model_name: str,
    prompt: str,
    video_aspect: VideoAspect,
    save_dir: str,
) -> str:
    """
    Call the video generation API for a single prompt.

    Endpoint resolution order:
      1. openrouter_video_endpoint  (full URL from config, highest priority)
      2. {base_url}/video/generations   (OpenAI-style dedicated video endpoint)
      3. {base_url}/videos/generations  (alternative plural form)
      4. {base_url}/chat/completions    (OpenRouter: many video models use this)

    Returns the local path of the saved video, or "" on failure.
    """
    prompt_hash = utils.md5(f"{model_name}:{prompt}")
    video_path = os.path.join(save_dir, f"ai-vid-{prompt_hash}.mp4")

    if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
        logger.info(f"AI-generated video already cached: {video_path}")
        return video_path

    aspect = VideoAspect(video_aspect)
    width, height = aspect.to_resolution()
    aspect_str = f"{width}:{height}"

    headers = {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": "https://github.com/harry0703/MoneyPrinterTurbo",
        "X-Title": "MoneyPrinterTurbo",
        "Content-Type": "application/json",
    }

    base = base_url.rstrip("/")

    # Build the ordered list of (endpoint_url, payload) to try
    custom = config.app.get("openrouter_video_endpoint", "").strip()
    candidates = []

    if custom:
        # User-supplied endpoint gets tried first and exclusively (no silent fallback)
        candidates = [(custom, {"model": model_name, "prompt": prompt, "aspect_ratio": aspect_str})]
    else:
        candidates = [
            # Dedicated video generation endpoints
            (f"{base}/video/generations",
             {"model": model_name, "prompt": prompt, "aspect_ratio": aspect_str}),
            (f"{base}/videos/generations",
             {"model": model_name, "prompt": prompt, "aspect_ratio": aspect_str}),
            # Chat completions — works for most OpenRouter video models (Veo, etc.)
            (f"{base}/chat/completions",
             {"model": model_name,
              "messages": [{"role": "user", "content": prompt}]}),
        ]

    result = None
    used_endpoint = None
    used_chat_format = False

    for endpoint, payload in candidates:
        logger.info(f"trying video generation endpoint: {endpoint} (model={model_name})")
        r, err = _try_post(endpoint, headers, payload)

        if err:
            logger.warning(f"  request error: {err}")
            continue

        if r.status_code == 404:
            logger.warning(f"  404 Not Found — skipping {endpoint}")
            continue

        if r.status_code in (401, 403):
            logger.error(
                f"  {r.status_code} Unauthorised/Forbidden — check your openrouter_api_key. "
                f"Stopping retry loop."
            )
            return ""

        try:
            r.raise_for_status()
        except Exception as e:
            logger.warning(f"  HTTP error {r.status_code}: {e}")
            continue

        result = r.json()
        used_endpoint = endpoint
        used_chat_format = "chat/completions" in endpoint
        break

    if result is None:
        logger.error(
            f"All video generation endpoints returned 404 or failed for model '{model_name}'.\n"
            f"  Tried: {', '.join(ep for ep, _ in candidates)}\n"
            f"  Fix: set openrouter_video_endpoint in config.toml to the correct URL.\n"
            f"  Example for OpenRouter: openrouter_video_endpoint = "
            f'"https://openrouter.ai/api/v1/chat/completions"'
        )
        return ""

    # Handle async generation (API returns a generation ID to poll)
    if "id" in result and result.get("status") in (None, "pending", "processing", "queued", "submitted"):
        logger.info(f"async generation started, polling for completion: id={result['id']}")
        try:
            result = _poll_openrouter_generation(
                generation_id=result["id"],
                poll_url=used_endpoint,
                headers=headers,
            )
        except Exception as e:
            logger.error(f"polling failed: {str(e)}")
            return ""

    # Extract video URL / base64 depending on response format
    if used_chat_format:
        video_url, video_b64 = _extract_video_from_chat_response(result)
    else:
        video_url, video_b64 = _extract_video_from_response(result)

    if not video_url and not video_b64:
        # One more attempt: maybe the chat response has a nested data/url structure
        video_url, video_b64 = _extract_video_from_response(result)

    if video_url:
        logger.info(f"downloading generated video from: {video_url[:80]}...")
        try:
            vid_r = requests.get(
                video_url,
                headers={"User-Agent": "Mozilla/5.0"},
                proxies=config.proxy,
                verify=_get_tls_verify(),
                timeout=(60, 300),
            )
            vid_r.raise_for_status()
            with open(video_path, "wb") as f:
                f.write(vid_r.content)
        except Exception as e:
            logger.error(f"failed to download generated video: {str(e)}")
            return ""
    elif video_b64:
        try:
            with open(video_path, "wb") as f:
                f.write(base64.b64decode(video_b64))
        except Exception as e:
            logger.error(f"failed to decode base64 video: {str(e)}")
            return ""
    else:
        logger.error(
            f"no video URL or base64 data found in response from {used_endpoint}.\n"
            f"  Full response: {result}\n"
            f"  The model '{model_name}' may not support video generation via this endpoint.\n"
            f"  Check OpenRouter docs and set openrouter_video_endpoint in config.toml."
        )
        return ""

    if os.path.exists(video_path) and os.path.getsize(video_path) > 0:
        logger.success(f"AI-generated video saved: {video_path}")
        return video_path

    return ""


def generate_single_video_openrouter(
    task_id: str,
    prompt: str,
    video_aspect: VideoAspect = VideoAspect.portrait,
    save_dir: str = "",
) -> str:
    """
    Generate one AI video clip for a given prompt.
    Convenience wrapper around _call_openrouter_video_api for per-prompt WebUI approval flows.
    Returns the local file path on success, or empty string on failure.
    """
    if not save_dir:
        save_dir = utils.storage_dir("cache_videos")

    material_directory = config.app.get("material_directory", "").strip()
    if material_directory == "task":
        material_directory = utils.task_dir(task_id)
    elif material_directory and not os.path.isdir(material_directory):
        material_directory = ""
    if material_directory:
        save_dir = material_directory

    os.makedirs(save_dir, exist_ok=True)

    api_key = config.app.get("openrouter_api_key", "")
    if not api_key:
        raise ValueError(
            "openrouter_api_key is not set in config.toml. "
            "Register at https://openrouter.ai/ to get an API key."
        )

    base_url = config.app.get("openrouter_base_url", "https://openrouter.ai/api/v1")
    model_name = config.app.get("openrouter_video_model", "google/veo-2")

    return _call_openrouter_video_api(
        api_key=api_key,
        base_url=base_url,
        model_name=model_name,
        prompt=prompt,
        video_aspect=video_aspect,
        save_dir=save_dir,
    )


def generate_videos_openrouter(
    task_id: str,
    prompts: List[str],
    video_aspect: VideoAspect = VideoAspect.portrait,
    save_dir: str = "",
) -> List[str]:
    """
    Generate video clips using the OpenRouter video generation API (or any compatible endpoint).
    Each prompt produces one video clip. Failures are skipped so partial results are returned.
    """
    if not save_dir:
        save_dir = utils.storage_dir("cache_videos")

    material_directory = config.app.get("material_directory", "").strip()
    if material_directory == "task":
        material_directory = utils.task_dir(task_id)
    elif material_directory and not os.path.isdir(material_directory):
        material_directory = ""
    if material_directory:
        save_dir = material_directory

    os.makedirs(save_dir, exist_ok=True)

    api_key = config.app.get("openrouter_api_key", "")
    if not api_key:
        raise ValueError(
            "openrouter_api_key is not set in config.toml. "
            "Register at https://openrouter.ai/ to get an API key."
        )

    base_url = config.app.get("openrouter_base_url", "https://openrouter.ai/api/v1")
    model_name = config.app.get("openrouter_video_model", "google/veo-2")

    logger.info(f"generating {len(prompts)} AI video clips via {model_name}")

    video_paths = []
    for i, prompt in enumerate(prompts):
        logger.info(f"generating clip {i + 1}/{len(prompts)}: {prompt[:80]}...")
        try:
            path = _call_openrouter_video_api(
                api_key=api_key,
                base_url=base_url,
                model_name=model_name,
                prompt=prompt,
                video_aspect=video_aspect,
                save_dir=save_dir,
            )
            if path:
                video_paths.append(path)
            else:
                logger.warning(f"clip {i + 1} generation returned no result, skipping")
        except Exception as e:
            logger.error(f"clip {i + 1} generation failed: {str(e)}")

    logger.success(f"generated {len(video_paths)}/{len(prompts)} AI video clips")
    return video_paths


if __name__ == "__main__":
    download_videos(
        "test123", ["Money Exchange Medium"], audio_duration=100, source="pixabay"
    )
