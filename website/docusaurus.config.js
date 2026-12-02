// Copyright 2026 Ronny Trommer <ronny@no42.org>
// SPDX-License-Identifier: Apache-2.0
//
// The olab user docs: docs only, no blog and no landing page. Pages are plain CommonMark, so they also
// read well in the repository browser. A broken link, anchor or Markdown link fails the build.

/** @type {import('@docusaurus/types').Config} */
const config = {
  title: 'olab',
  url: 'http://localhost',
  baseUrl: '/',
  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',
  markdown: {
    format: 'detect',
    hooks: {onBrokenMarkdownLinks: 'throw'},
  },
  presets: [
    [
      'classic',
      {
        docs: {routeBasePath: '/', sidebarPath: './sidebars.js'},
        blog: false,
        pages: false,
      },
    ],
  ],
  themeConfig: {
    navbar: {title: 'olab'},
  },
};

module.exports = config;
