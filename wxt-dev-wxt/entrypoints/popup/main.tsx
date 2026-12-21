import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App.tsx';
import './style.css';
import { applyDocumentDirection, applyDocumentLanguage } from '@/entrypoints/utils/i18n.ts';
import { isAndroid } from '@/entrypoints/utils/android.ts';
import { isDockerBuild } from '@/entrypoints/utils/dockerNotify.ts';
import { checkBackgroundBuild } from '@/entrypoints/utils/dockerBackgroundCheck.ts';

// index.html says lang="en"; the served catalogue may be another language.
applyDocumentLanguage(document);
// A right-to-left catalogue mirrors the layout.
applyDocumentDirection(document);
// Firefox for Android shows the popup as a full-screen page, not a 360 px panel.
if (isAndroid(navigator.userAgent)) document.documentElement.classList.add('android');

// Docker builds only: the background may still be the one Chromium registered
// from an older image, and this page's scripts come from the disk. Nothing is
// awaited: the popup shows either way, and the reload, if there is one, closes
// this page a moment later (see dockerBackgroundCheck.ts).
if (isDockerBuild) void checkBackgroundBuild();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
