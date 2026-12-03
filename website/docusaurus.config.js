// Copyright 2026 Ronny Trommer <ronny@no42.org>
// SPDX-License-Identifier: Apache-2.0
//
// The olab user docs and one landing page, src/pages/index.js. There is no blog. Docs pages are plain
// CommonMark, so they also read well in the repository browser. A broken link, anchor or Markdown link
// fails the build.

// Code blocks are dark in light and dark mode. The colours are set here, so no theme package is imported.
const slateStyles = [
  {types: ['comment', 'prolog', 'doctype', 'cdata'], style: {color: '#9aa4b2'}},
  {types: ['string', 'keyword', 'attr-name', 'function', 'tag', 'builtin'], style: {color: '#a5a5ff'}},
];
const slateCode = {plain: {color: '#dbe1ea', backgroundColor: '#0b0e14'}, styles: slateStyles};
const slateCodeLight = {plain: {color: '#dbe1ea', backgroundColor: '#151a23'}, styles: slateStyles};

/** @type {import('@docusaurus/types').Config} */
const config = {
  title: 'OpenLab',
  favicon: 'img/logo.svg',
  // A deployment sets where the site is served; a local build stays on localhost.
  url: process.env.OLAB_DOCS_URL || 'http://localhost',
  baseUrl: process.env.OLAB_DOCS_BASE_URL || '/',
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
        theme: {customCss: './src/css/custom.css'},
      },
    ],
  ],
  themeConfig: {
    colorMode: {respectPrefersColorScheme: true},
    prism: {theme: slateCodeLight, darkTheme: slateCode},
    navbar: {
      title: 'OpenLab',
      logo: {alt: 'OpenLab logo', src: 'img/logo.svg'},
      items: [
        {type: 'docSidebar', sidebarId: 'quickstart', label: 'Quickstart', position: 'left'},
        {type: 'docSidebar', sidebarId: 'build', label: 'Build your own lab', position: 'left'},
        {type: 'docSidebar', sidebarId: 'reference', label: 'Reference', position: 'left'},
        {type: 'docSidebar', sidebarId: 'operations', label: 'Operations', position: 'left'},
        {href: 'https://github.com/opennms-forge/olab', label: 'Source', position: 'right'},
      ],
    },
  },
};

module.exports = config;
