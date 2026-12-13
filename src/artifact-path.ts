import { basename, resolve, sep } from 'node:path';

/**
 * Resolve a server-supplied artifact filename into a strictly confined path
 * inside `destDir`.
 *
 * Enforces path.basename() + resolve(destDir, name).startsWith(resolve(destDir) + sep)
 * and rejects NUL/control bytes, absolute paths, drive letters, and `..` segments
 * so untrusted server filenames cannot traverse outside the target directory.
 */
export function resolveSafeArtifactPath(
  rawFilename: string,
  destDir: string = process.cwd(),
): string {
  if (typeof rawFilename !== 'string' || !rawFilename.trim()) {
    throw new Error('Invalid artifact filename: empty');
  }
  if (/[\x00-\x1f\x7f]/.test(rawFilename)) {
    throw new Error('Invalid artifact filename: contains control characters');
  }
  const normalized = rawFilename.replace(/\\/g, '/');
  if (normalized.startsWith('/') || /^[A-Za-z]:/.test(normalized)) {
    throw new Error(`Unsafe artifact filename (absolute path): ${rawFilename}`);
  }
  const segments = normalized.split('/');
  if (segments.some(seg => seg === '..')) {
    throw new Error(`Unsafe artifact filename (path traversal): ${rawFilename}`);
  }

  const safeName = basename(normalized);
  if (!safeName || safeName === '.' || safeName === '..') {
    throw new Error(`Unsafe artifact filename: ${rawFilename}`);
  }

  const resolvedDir = resolve(destDir);
  const destPath = resolve(resolvedDir, safeName);
  const confinedPrefix = resolvedDir.endsWith(sep) ? resolvedDir : resolvedDir + sep;
  if (!destPath.startsWith(confinedPrefix)) {
    throw new Error(`Artifact destination escapes target directory: ${rawFilename}`);
  }
  return destPath;
}
