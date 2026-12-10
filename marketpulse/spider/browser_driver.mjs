/**
 * Playwright driver for the MarketPulse spider.
 *
 * A long-lived Node process owns one visible Chrome window (persistent context)
 * so a mission does not flash a new browser for every page. Python speaks a
 * newline-delimited JSON protocol over stdin/stdout.
 *
 * Safety: the driver never clicks, types, logs in or downloads. Its only
 * `evaluate` calls are read-only lookups of navigation status and metadata;
 * page text is still treated as untrusted data in Python.
 */
import { chromium } from 'playwright-core';
import readline from 'node:readline';

const options = JSON.parse(process.argv[2] || '{}');
let context = null;
let page = null;
let closed = false;

function reply(payload) {
  process.stdout.write(JSON.stringify(payload) + '\n');
}

async function ensurePage() {
  if (page && !page.isClosed()) return page;
  if (!context) {
    context = await chromium.launchPersistentContext(options.profile, {
      channel: 'chrome',
      headless: Boolean(options.headless),
      viewport: { width: options.width || 1440, height: options.height || 900 },
      acceptDownloads: false,
      locale: options.locale || 'en-US',
      args: [
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-extensions',
        '--disable-sync',
        '--disable-background-networking',
        '--disable-component-update',
      ],
    });
    await context.route('**/*', (route) => {
      const type = route.request().resourceType();
      if (['image', 'font', 'media'].includes(type)) {
        return route.abort().catch(() => {});
      }
      return route.continue().catch(() => {});
    });
    context.on('page', (newPage) => {
      newPage.on('dialog', (dialog) => dialog.dismiss().catch(() => {}));
    });
  }
  page = context.pages()[0] || (await context.newPage());
  page.on('dialog', (dialog) => dialog.dismiss().catch(() => {}));
  page.setDefaultTimeout(options.timeout || 30000);
  return page;
}

async function open(target) {
  const active = await ensurePage();
  let status = null;
  let error = null;
  try {
    const response = await active.goto(target.url, {
      waitUntil: 'domcontentloaded',
      timeout: target.timeout || options.timeout || 30000,
    });
    status = response ? response.status() : null;
    await active.waitForTimeout(target.settle || 800);
    if (status === null) {
      try {
        status = await active.evaluate(() => {
          const entry = performance.getEntriesByType('navigation')[0];
          return entry && entry.responseStatus ? entry.responseStatus : null;
        });
      } catch (_) {
        status = null;
      }
    }
  } catch (err) {
    error = String(err && err.message ? err.message : err);
  }

  let html = '';
  let title = '';
  let finalUrl = target.url;
  let meta = {};
  try {
    html = await active.content();
    title = await active.title();
    finalUrl = active.url();
    meta = await active.evaluate(() => {
      const out = { time: null };
      for (const node of Array.from(document.querySelectorAll('meta'))) {
        const key = node.getAttribute('property') || node.getAttribute('name');
        if (!key) continue;
        if (!(key in out)) out[key] = (node.getAttribute('content') || '').slice(0, 2000);
      }
      const time = document.querySelector('time[datetime]');
      if (time) out.time = time.getAttribute('datetime');
      return out;
    });
  } catch (err) {
    error = error || String(err && err.message ? err.message : err);
  }

  let screenshot = null;
  if (target.screenshot !== false) {
    try {
      const buffer = await active.screenshot({ type: 'png', fullPage: false });
      screenshot = buffer.toString('base64');
    } catch (err) {
      error = error || String(err && err.message ? err.message : err);
    }
  }

  return {
    ok: !error || Boolean(html),
    url: target.url,
    final_url: finalUrl,
    status,
    title,
    html: html.slice(0, 600000),
    meta,
    screenshot,
    error,
  };
}

async function shutdown() {
  if (closed) return;
  closed = true;
  try {
    if (context) await context.close();
  } catch (_) {
    /* already gone */
  }
  process.exit(0);
}

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', async (line) => {
  let message;
  try {
    message = JSON.parse(line);
  } catch (err) {
    reply({ id: null, ok: false, error: 'bad JSON command' });
    return;
  }
  const { id, cmd } = message;
  try {
    if (cmd === 'ping') {
      reply({ id, ok: true, chrome: await chromium.executablePath().catch(() => null) });
    } else if (cmd === 'open') {
      reply({ id, ...(await open(message)) });
    } else if (cmd === 'screenshot') {
      const active = await ensurePage();
      const buffer = await active.screenshot({ type: 'png', fullPage: false });
      reply({ id, ok: true, screenshot: buffer.toString('base64') });
    } else if (cmd === 'close') {
      reply({ id, ok: true });
      await shutdown();
    } else {
      reply({ id, ok: false, error: 'unknown command: ' + cmd });
    }
  } catch (err) {
    reply({ id, ok: false, error: String(err && err.message ? err.message : err) });
  }
});
rl.on('close', shutdown);

process.on('uncaughtException', (err) => {
  reply({ ok: false, fatal: String(err && err.message ? err.message : err) });
});
process.on('unhandledRejection', (err) => {
  reply({ ok: false, fatal: String(err && err.message ? err.message : err) });
});
