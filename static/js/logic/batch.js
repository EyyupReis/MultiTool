// Pure helpers for "Toplu ekle" (pattern / URL list), the preview checklist and list import.
// No DOM access so they can be unit-tested in node.

import { normalizeUrl, urlsFromText } from './downloads.js';

export const BULK_LIMIT = 500;

/** "https://x/img[001-120].jpg" → true: a single line with at least one [a-b] range. */
export function looksLikePattern(text) {
  const value = String(text || '').trim();
  if (!value || /\s/.test(value)) return false;
  return /\[(\d+-\d+|[a-z]-[a-z]|[A-Z]-[A-Z])\]/.test(value);
}

/** Several URLs pasted one per line (or separated by spaces) → unique normalized list. */
export function parseUrlList(text, limit = 1000) {
  return urlsFromText(text, limit);
}

/**
 * Checklist state for a preview list.
 * → {count, total, all, none, indeterminate, overLimit}
 */
export function selectionSummary(urls, selected, limit = BULK_LIMIT) {
  const total = (urls || []).length;
  let count = 0;
  for (const url of urls || []) if (selected.has(url)) count += 1;
  return {
    count,
    total,
    all: total > 0 && count === total,
    none: count === 0,
    indeterminate: count > 0 && count < total,
    overLimit: count > limit,
  };
}

/** Select-all checkbox: everything when not all are selected, otherwise nothing. */
export function toggleAll(urls, selected) {
  const summary = selectionSummary(urls, selected, Infinity);
  return summary.all ? new Set() : new Set(urls);
}

/** Items for POST /api/downloads/bulk, in list order, capped at the server limit. */
export function bulkItems(urls, selected, limit = BULK_LIMIT) {
  return (urls || []).filter(url => selected.has(url)).slice(0, limit).map(url => ({ url }));
}

/** "Yeni: 118 · zaten listede: 2" style result text for /bulk and /import responses. */
export function bulkResultText(result, start = true) {
  const created = Array.isArray(result?.created) ? result.created.length : 0;
  const duplicates = Math.max(0, Math.round(Number(result?.duplicates) || 0));
  const parts = [];
  if (created) parts.push(`${created} indirme ${start ? 'eklendi' : 'kuyruğa eklendi'}`);
  else parts.push('Yeni indirme eklenmedi');
  if (duplicates) parts.push(`${duplicates} tanesi zaten listede`);
  return `${parts.join(' · ')}.`;
}

function itemFrom(entry) {
  if (typeof entry === 'string') {
    const url = normalizeUrl(entry);
    return url ? { url } : null;
  }
  if (!entry || typeof entry !== 'object') return null;
  const url = normalizeUrl(entry.url);
  if (!url) return null;
  const item = { url };
  if (typeof entry.filename === 'string' && entry.filename.trim()) item.filename = entry.filename.trim().slice(0, 250);
  const page = normalizeUrl(entry.page_url);
  if (page) item.page_url = page;
  return item;
}

/**
 * Parse an imported list file. Accepts our export JSON (`[{url, filename, page_url}]`),
 * `{items: [...]}`, a JSON array of URL strings, or plain text with one URL per line.
 * Never carries headers/cookies. → {items, skipped}
 */
export function importItems(text) {
  let entries = null;
  const source = String(text || '').replace(/^﻿/, '');
  try {
    const data = JSON.parse(source);
    if (Array.isArray(data)) entries = data;
    else if (data && Array.isArray(data.items)) entries = data.items;
    else if (data && Array.isArray(data.downloads)) entries = data.downloads;
  } catch {
    entries = null;
  }
  if (!entries) {
    const urls = parseUrlList(source);
    return { items: urls.map(url => ({ url })), skipped: 0 };
  }
  const seen = new Set();
  const items = [];
  let skipped = 0;
  for (const entry of entries) {
    const item = itemFrom(entry);
    if (!item || seen.has(item.url)) { skipped += 1; continue; }
    seen.add(item.url);
    items.push(item);
  }
  return { items, skipped };
}

/** File name for "Dışa aktar": multitool-indirmeler-2026-11-26.json */
export function exportFileName(now = new Date()) {
  const pad = value => String(value).padStart(2, '0');
  return `multitool-indirmeler-${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}.json`;
}
