// Copyright 2026 Ronny Trommer <ronny@no42.org>
// SPDX-License-Identifier: Apache-2.0
//
// The OpenLab logo: a lab flask with three machines in it, on a small screen tile. The same drawing
// is in static/img/logo.svg for the header and the browser tab, and tests/test_site.py compares both.
// The flask spans 1 to 15 on both axes, and the view box is square around its centre at 8,8.
// The paths stay inline: a "use" element without x and y starts at 0,0 and shifts the drawing off centre.

import React from 'react';
import styles from './FlaskLogo.module.css';

const LIQUID = 'M4 9h8v2h-8z M3 11h10v2h-10z M2 13h12v1h-12z';
const MACHINES = 'M6 8h4v1h-4z M5 10h6v1h-6z M4 12h8v1h-8z';
const GLASS =
  'M5 1h6v1h-6z M6 2h1v3h-1z M9 2h1v3h-1z M5 5h1v2h-1z M10 5h1v2h-1z M4 7h1v2h-1z M11 7h1v2h-1z M3 9h1v2h-1z M12 9h1v2h-1z M2 11h1v2h-1z M13 11h1v2h-1z M1 13h1v1h-1z M14 13h1v1h-1z M1 14h14v1h-14z';

// With `animated`, three bubbles rise from the liquid through the neck, and the tile gets scanlines.
export default function FlaskLogo({animated = false, size = 28}) {
  return (
    <span
      className={animated ? `${styles.tile} ${styles.moving}` : styles.tile}
      style={{width: size, height: size}}
      role="img"
      aria-label="OpenLab logo">
      <svg viewBox="-3 -3 22 22" shapeRendering="crispEdges" aria-hidden="true">
        <path className={styles.liquid} d={LIQUID} />
        <path className={styles.machines} d={MACHINES} />
        <path className={styles.glass} d={GLASS} />
        {animated && (
          <>
            <rect className={styles.bubble} x="7" y="11" width="1" height="1" />
            <rect className={styles.bubble} x="8" y="11" width="1" height="1" />
            <rect className={styles.bubble} x="7.5" y="11" width="1" height="1" />
          </>
        )}
      </svg>
    </span>
  );
}
