function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function appendQueryParamPreservingRawUrl(rawUrl: string, key: string, value: string): string {
  const encodedKey = encodeURIComponent(key);
  const encodedValue = encodeURIComponent(value);
  const hashIndex = rawUrl.indexOf("#");
  const baseAndSearch = hashIndex >= 0 ? rawUrl.slice(0, hashIndex) : rawUrl;
  const hash = hashIndex >= 0 ? rawUrl.slice(hashIndex) : "";
  const queryIndex = baseAndSearch.indexOf("?");

  if (queryIndex < 0) {
    return `${baseAndSearch}?${encodedKey}=${encodedValue}${hash}`;
  }

  const base = baseAndSearch.slice(0, queryIndex);
  const search = baseAndSearch.slice(queryIndex + 1);
  const pairPattern = new RegExp(`(^|&)${escapeRegExp(encodedKey)}=[^&]*`);
  if (pairPattern.test(search)) {
    return `${base}?${search.replace(pairPattern, `$1${encodedKey}=${encodedValue}`)}${hash}`;
  }

  const separator = search.length > 0 ? "&" : "";
  return `${base}?${search}${separator}${encodedKey}=${encodedValue}${hash}`;
}

export function applyRendererLowMemoryUrlHint(rawUrl: string, enabled: boolean): string {
  if (!enabled) return rawUrl;
  return appendQueryParamPreservingRawUrl(rawUrl, "lowMemory", "1");
}

module.exports = {
  applyRendererLowMemoryUrlHint,
};
