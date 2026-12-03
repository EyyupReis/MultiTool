/*
 * Service worker entry. The version is part of the file name on purpose: Chromium keeps
 * running the stored worker of an unpacked (--load-extension) extension as long as the
 * script name is unchanged, even after the files were updated and the browser restarted.
 * On every release rename this file together with manifest.json (tests check it).
 */
import './background.js';
