"""Build an opt-in DOM image probe; classify its measured results locally."""

import json
from typing import Annotated, Literal

from pydantic import Field, StrictBool

from app.taobao_publish.capture import (
    ProbeKind as ProbeKind,
    ProbeRegistry as ProbeRegistry,
)
from app.taobao_publish.models import (
    DEFAULT_ASPECT_TOLERANCE,
    AspectTolerance,
    DomainModel,
    ImageAspect,
    NonBlankText,
    PixelDimension,
    image_aspect,
)


class ImageMeasurement(DomainModel):
    url: NonBlankText
    width: PixelDimension
    height: PixelDimension
    sources: tuple[Literal['src', 'srcset', 'background-image', 'data-*'], ...]


class CollectionDiagnostics(DomainModel):
    scanned_elements: int = 0
    candidate_count: int = 0
    load_errors: int = 0
    load_timeouts: int = 0
    candidate_limit_hit: bool = False
    element_limit_hit: bool = False
    root_missing: bool = False


class ImageCollection(DomainModel):
    images: tuple[ImageMeasurement, ...]
    diag: CollectionDiagnostics = Field(default_factory=CollectionDiagnostics)


class RatioPolicy(DomainModel):
    ratio_tolerance: AspectTolerance = DEFAULT_ASPECT_TOLERANCE
    allow_square_fallback: StrictBool = False


class RatioDiagnostics(DomainModel):
    status: Literal['portrait_found', 'missing_portrait', 'square_fallback']
    portrait_count: int
    square_count: int
    other_ratio_count: int
    collection: CollectionDiagnostics


class ImageClassification(DomainModel):
    main_1_1: tuple[ImageMeasurement, ...]
    main_3_4: tuple[ImageMeasurement, ...]
    diag: RatioDiagnostics


def classify_images(
    collection: ImageCollection,
    policy: RatioPolicy | None = None,
) -> ImageClassification:
    policy = policy or RatioPolicy()
    square = []
    portrait = []
    for image in collection.images:
        aspect = image_aspect(image.width, image.height, policy.ratio_tolerance)
        if aspect == ImageAspect.SQUARE:
            square.append(image)
        elif aspect == ImageAspect.PORTRAIT:
            portrait.append(image)
    use_fallback = (
        not portrait and bool(square) and policy.allow_square_fallback
    )
    status = 'portrait_found' if portrait else 'missing_portrait'
    if use_fallback:
        status = 'square_fallback'
    return ImageClassification(
        main_1_1=tuple(square),
        main_3_4=tuple(square[:1] if use_fallback else portrait),
        diag=RatioDiagnostics(
            status=status,
            square_count=len(square),
            portrait_count=len(portrait),
            other_ratio_count=len(collection.images)
            - len(square)
            - len(portrait),
            collection=collection.diag,
        ),
    )


class _CollectorOptions(DomainModel):
    root_selector: NonBlankText | None
    max_elements: Annotated[int, Field(strict=True, ge=1, le=10_000)]
    max_candidates: Annotated[int, Field(strict=True, ge=1, le=200)]
    timeout_ms: Annotated[int, Field(strict=True, ge=1, le=10_000)]


def build_image_collector_js(
    *,
    root_selector: str | None = None,
    max_elements: int = 2000,
    max_candidates: int = 48,
    timeout_ms: int = 3000,
) -> str:
    """Return a browser expression resolving to the ImageCollection JSON shape.

    This reads the currently mounted DOM without clicking or scrolling. Run it
    in the caller's selected gallery after any required rendering/scrolling.
    """
    options = _CollectorOptions(
        root_selector=root_selector,
        max_elements=max_elements,
        max_candidates=max_candidates,
        timeout_ms=timeout_ms,
    )
    return f'({_COLLECT_JS})({json.dumps(options.model_dump())})'


_COLLECT_JS = r"""async (opts) => {
  const diag = {
    scanned_elements: 0, candidate_count: 0, load_errors: 0, load_timeouts: 0,
    candidate_limit_hit: false, element_limit_hit: false, root_missing: false,
  };
  const root = opts.root_selector === null
    ? document.body : document.querySelector(opts.root_selector);
  if (!root) {
    diag.root_missing = true;
    return { images: [], diag };
  }

  const candidates = new Map();
  const hosts = ['alicdn.com', 'taobaocdn.com'];
  function add(raw, source) {
    if (!raw || !raw.trim()) return;
    let url;
    try { url = new URL(raw, document.baseURI); } catch { return; }
    const host = url.hostname;
    if (!['http:', 'https:'].includes(url.protocol) || url.port ||
        url.username || url.password ||
        !hosts.some(base => host === base || host.endsWith(`.${base}`))) return;
    if (!candidates.has(url.href)) {
      if (candidates.size === opts.max_candidates) {
        diag.candidate_limit_hit = true;
        return;
      }
      candidates.set(url.href, new Set());
    }
    candidates.get(url.href).add(source);
  }

  function addSrcset(value, source) {
    let rest = value;
    while ((rest = rest.replace(/^[\s,]+/, ''))) {
      const token = rest.match(/^\S+/)[0];
      const url = token.replace(/,+$/, '');
      add(url, source);
      rest = rest.slice(token.length);
      if (url === token) {
        const comma = rest.indexOf(',');
        rest = comma < 0 ? '' : rest.slice(comma + 1);
      }
    }
  }

  const walk = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
  let element = root;
  for (; element && diag.scanned_elements < opts.max_elements;
       element = walk.nextNode()) {
    diag.scanned_elements++;
    if (element.localName === 'img') {
      add(element.src, 'src');
      if (element.currentSrc !== element.src) add(element.currentSrc, 'srcset');
    }
    if (element.localName === 'img' || element.localName === 'source') {
      addSrcset(element.getAttribute('srcset') || '', 'srcset');
    }
    const background = getComputedStyle(element).backgroundImage;
    for (const match of background.matchAll(
      /url\(\s*(?:"([^"]*)"|'([^']*)'|([^\s)]+))\s*\)/gi
    )) add(match[1] ?? match[2] ?? match[3], 'background-image');
    for (const { name, value } of element.attributes) {
      if (name.startsWith('data-') && /^(?:https?:)?\/\//i.test(value.trim())) {
        addSrcset(value, 'data-*');
      }
    }
  }
  diag.element_limit_hit = Boolean(element);
  diag.candidate_count = candidates.size;

  function measure([url, sources]) {
    return new Promise(resolve => {
      const image = new Image();
      image.referrerPolicy = 'no-referrer';
      function finish(error) {
        clearTimeout(timer);
        image.onload = image.onerror = null;
        if (error) {
          diag[error]++;
          if (error === 'load_timeouts') image.removeAttribute('src');
          resolve(null);
        } else {
          resolve({ url, width: image.naturalWidth, height: image.naturalHeight,
                    sources: [...sources] });
        }
      }
      const timer = setTimeout(() => finish('load_timeouts'), opts.timeout_ms);
      image.onload = () => finish(
        image.naturalWidth && image.naturalHeight ? null : 'load_errors'
      );
      image.onerror = () => finish('load_errors');
      image.src = url;
    });
  }

  const entries = [...candidates];
  const images = [];
  for (let offset = 0; offset < entries.length; offset += 8) {
    const measured = await Promise.all(entries.slice(offset, offset + 8).map(measure));
    images.push(...measured.filter(Boolean));
  }
  return { images, diag };
}"""
