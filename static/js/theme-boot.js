// Classic (non-module) script loaded in <head>: applies the saved theme before first paint.
(function () {
  'use strict';
  var theme = 'dark';
  try {
    var saved = localStorage.getItem('multitool-theme') || localStorage.getItem('transkript-theme');
    if (saved === 'light') theme = 'light';
  } catch (error) { /* storage unavailable */ }
  document.documentElement.dataset.theme = theme;
})();
