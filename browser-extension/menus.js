/*
 * Context menus: "MultiTool ile indir" and "MultiTool ile yazıya dönüştür"
 * on links, video and audio, page entries on media sites, and the page
 * link grabber ("Sayfadaki tüm bağlantıları indir").
 */

import {YTDLP_PAGE_PATTERNS} from './sources.js';

export const MENU_IDS = Object.freeze({
  download: 'mt-download',
  transcribe: 'mt-transcribe',
  downloadPage: 'mt-download-page',
  transcribePage: 'mt-transcribe-page',
  grabLinks: 'mt-grab-links',
});

const HTTP_PAGES = ['http://*/*', 'https://*/*'];

export const MENU_ITEMS = Object.freeze([
  {
    id: MENU_IDS.download,
    title: 'MultiTool ile indir',
    contexts: ['link', 'video', 'audio'],
    documentUrlPatterns: HTTP_PAGES,
  },
  {
    id: MENU_IDS.transcribe,
    title: 'MultiTool ile yazıya dönüştür',
    contexts: ['link', 'video', 'audio'],
    documentUrlPatterns: HTTP_PAGES,
  },
  {
    id: MENU_IDS.downloadPage,
    title: 'MultiTool ile indir',
    contexts: ['page'],
    documentUrlPatterns: [...YTDLP_PAGE_PATTERNS],
  },
  {
    id: MENU_IDS.transcribePage,
    title: 'MultiTool ile yazıya dönüştür',
    contexts: ['page'],
    documentUrlPatterns: HTTP_PAGES,
  },
  {
    id: MENU_IDS.grabLinks,
    title: 'Sayfadaki tüm bağlantıları indir',
    contexts: ['page'],
    documentUrlPatterns: HTTP_PAGES,
  },
]);

/** (Re)creates all menu items; call from runtime.onInstalled. */
export async function createMenus(chrome) {
  await chrome.contextMenus.removeAll();
  for (const item of MENU_ITEMS) {
    chrome.contextMenus.create(item, () => void chrome.runtime.lastError);
  }
}

/** "download" | "transcribe" | "grab" | null for a menu item id. */
export function menuAction(menuItemId) {
  switch (menuItemId) {
    case MENU_IDS.download:
    case MENU_IDS.downloadPage:
      return 'download';
    case MENU_IDS.transcribe:
    case MENU_IDS.transcribePage:
      return 'transcribe';
    case MENU_IDS.grabLinks:
      return 'grab';
    default:
      return null;
  }
}
