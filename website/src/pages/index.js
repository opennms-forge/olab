// Copyright 2026 Ronny Trommer <ronny@no42.org>
// SPDX-License-Identifier: Apache-2.0
//
// The landing page. The docs stay plain Markdown, so the hero and the cards live here.
// tests/test_site.py checks that every link names a docs page and that every olab command parses.

import React from 'react';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import FlaskLogo from '../components/FlaskLogo';
import styles from './index.module.css';

// Commands with lines they really print. `check` and `up` print more than this, so the output is cut short.
const SESSION = [
  '$ olab check',
  'ok    providers.kvm.jump_host  virsh answers',
  'ok    providers.kvm.jump_host  /dev/kvm present',
  '$ olab up -f core-single.yml',
  'core-single is up on kvm (jump host 192.0.2.10)',
  '$ olab down core-single',
  'core-single is down',
];

// A passed check starts with "ok". The mark gets the logo's violet.
function Line({text}) {
  if (!text.startsWith('ok ')) {
    return text;
  }
  return (
    <>
      <span className={styles.ok}>ok</span>
      {text.slice(2)}
    </>
  );
}

const QUICKSTARTS = [
  {title: 'Compose', text: 'A first lab in containers on localhost.', to: '/quickstart/compose'},
  {title: 'KVM', text: 'A first lab on a libvirt host.', to: '/quickstart/kvm'},
  {title: 'Proxmox VE', text: 'A first lab on a Proxmox VE node.', to: '/quickstart/proxmox'},
  {title: 'vSphere', text: 'A first lab through vCenter.', to: '/quickstart/vsphere'},
];

const SECTIONS = [
  {
    title: 'Build your own lab',
    text: 'Start from a catalog spec, then add a gateway or a monitoring VM.',
    to: '/build-your-own-lab/catalog',
  },
  {title: 'Reference', text: 'Every command, the config file and the lab spec.', to: '/reference/commands/'},
  {
    title: 'Operations',
    text: 'Pin the version, read the upgrade notes and the known limitations.',
    to: '/operations/pin-the-version',
  },
];

function Cards({items}) {
  return (
    <div className={styles.cards}>
      {items.map((item) => (
        <Link key={item.to} className={styles.card} to={item.to}>
          <strong>{item.title}</strong>
          <span>{item.text}</span>
        </Link>
      ))}
    </div>
  );
}

export default function Home() {
  return (
    <Layout title="Lab infrastructure for virtual machines and containers" description="OpenLab builds labs from one YAML file, as virtual machines on Proxmox VE, KVM or vSphere, or as containers on your own machine.">
      <main className={styles.page}>
        <section className={styles.hero}>
          <div>
            <FlaskLogo animated size={84} />
            <h1>Lab infrastructure for virtual machines and containers</h1>
            <p>
              Describe a lab in one YAML file. olab builds it on Proxmox VE, KVM or vSphere, or as containers
              on your own machine. It tells you where everything is, and tears it down again.
            </p>
            <a className={styles.primary} href="#quickstart">
              Get started
            </a>
            <Link className={styles.secondary} to="/reference/commands/">
              Reference
            </Link>
          </div>
          <div className={styles.terminal}>
            <div className={styles.frame}>
              <i />
              <i />
              <i />
            </div>
            <pre>
              {SESSION.map((line) => (
                <span key={line}>
                  <Line text={line} />
                  {'\n'}
                </span>
              ))}
            </pre>
          </div>
        </section>

        <p className={styles.note}>
          The kinds shipped today build OpenNMS stacks.{' '}
          <Link to="/reference/lab-specs/components#kinds">See the kinds.</Link>
        </p>

        <h2 id="quickstart" className={styles.label}>
          Quickstart
        </h2>
        <Cards items={QUICKSTARTS} />

        <h2 className={styles.label}>Then</h2>
        <Cards items={SECTIONS} />
      </main>
    </Layout>
  );
}
