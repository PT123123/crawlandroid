#!/usr/bin/env node
// Integration wrapper only; the MCP implementation remains the upstream package.
import { spawn, spawnSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { delimiter, dirname, isAbsolute, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../..');
const require = createRequire(import.meta.url);
const expectedVersion = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'))
  .dependencies['@mobilenext/mobile-mcp'];

function upstream() {
  let manifest;
  try {
    manifest = require.resolve('@mobilenext/mobile-mcp/package.json');
  } catch {
    throw new Error('Mobile MCP is not installed. Run npm ci from the repository root.');
  }
  const pkg = JSON.parse(readFileSync(manifest, 'utf8'));
  if (pkg.version !== expectedVersion) {
    throw new Error(`Expected Mobile MCP ${expectedVersion}, found ${pkg.version}. Run npm ci.`);
  }
  return join(dirname(manifest), pkg.bin['mcp-server-mobile']);
}

function environment() {
  const env = { ...process.env, MOBILEMCP_DISABLE_TELEMETRY: '1' };
  const adb = adbPath();
  if (isAbsolute(adb)) {
    env.PATH = `${dirname(adb)}${delimiter}${process.env.PATH ?? ''}`;
  }
  return env;
}

function adbPath() {
  const executable = process.platform === 'win32' ? 'adb.exe' : 'adb';
  for (const sdk of [process.env.ANDROID_HOME, process.env.ANDROID_SDK_ROOT,
    process.platform === 'win32' && process.env.LOCALAPPDATA
      ? join(process.env.LOCALAPPDATA, 'Android', 'Sdk') : null]) {
    if (sdk && existsSync(join(sdk, 'platform-tools', executable))) {
      return join(sdk, 'platform-tools', executable);
    }
  }
  return executable;
}

function check() {
  console.log(`Node.js: ${process.version}`);
  console.log(`Mobile MCP: ${expectedVersion} (${upstream()})`);
  const result = spawnSync(adbPath(), ['version'], { encoding: 'utf8', timeout: 10000 });
  if (result.error || result.status !== 0) {
    throw new Error('adb is unavailable. Install Android platform-tools and set ANDROID_HOME or PATH.');
  }
  console.log(result.stdout.trim());
  console.log('Environment check passed. No device was operated or crawler started.');
}

function start() {
  // Import in this process: stdout belongs exclusively to the stdio MCP protocol.
  // Only stdio is exposed by this wrapper; no HTTP listener is opened.
  Object.assign(process.env, environment());
  process.argv = [process.execPath, upstream(), '--stdio'];
  require(upstream());
}

function configure() {
  upstream();
  const directory = join(root, '.codex');
  const target = join(directory, 'config.toml');
  const existing = existsSync(target) ? readFileSync(target, 'utf8') : '';
  if (/^\s*\[mcp_servers\.crawlandroid_mobile(?:\]|\.)/m.test(existing)) {
    throw new Error('crawlandroid_mobile already exists in .codex/config.toml; review it before changing it.');
  }
  // JSON strings are valid TOML basic strings for these paths (including Windows).
  const config = [
    '[mcp_servers.crawlandroid_mobile]',
    `command = ${JSON.stringify(process.execPath)}`,
    `args = [${JSON.stringify(join(here, 'cli.mjs'))}, "start"]`,
    `cwd = ${JSON.stringify(root)}`,
    'startup_timeout_sec = 30',
    'tool_timeout_sec = 60',
    'disabled_tools = ["mobile_login_to_cloud_provider", "mobile_list_remote_devices", "mobile_allocate_remote_device", "mobile_release_remote_device"]',
    '',
  ].join('\n');
  mkdirSync(directory, { recursive: true });
  writeFileSync(target, `${existing}${existing && !existing.endsWith('\n') ? '\n' : ''}\n${config}`);
  console.log('Added crawlandroid_mobile to .codex/config.toml (local, ignored by Git).');
  console.log('Reopen the project/session to load the server; project MCP config requires a trusted project.');
}

async function smoke() {
  // Exercise the installed server's real protocol, without calling device tools.
  const child = spawn(process.execPath, [join(here, 'cli.mjs'), 'start'], {
    cwd: root, env: environment(), stdio: ['pipe', 'pipe', 'pipe'],
  });
  let buffer = '';
  let errors = '';
  const pending = new Map();
  let nextId = 1;
  const rejectPending = error => {
    for (const request of pending.values()) request.reject(error);
    pending.clear();
  };
  child.stderr.on('data', data => { errors = (errors + data).slice(-4000); });
  child.on('error', rejectPending);
  child.on('exit', code => rejectPending(new Error(`MCP exited (${code}): ${errors}`)));
  child.stdout.on('data', data => {
    buffer += data.toString();
    let end;
    while ((end = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, end).trim();
      buffer = buffer.slice(end + 1);
      if (!line) continue;
      let response;
      try { response = JSON.parse(line); }
      catch { rejectPending(new Error(`Non-protocol stdout: ${line}`)); continue; }
      const request = pending.get(response.id);
      if (!request) continue;
      pending.delete(response.id);
      if (response.error) request.reject(new Error(JSON.stringify(response.error)));
      else request.resolve(response.result);
    }
  });
  function request(method, params = {}) {
    return new Promise((resolveRequest, reject) => {
      const id = nextId++;
      pending.set(id, { resolve: resolveRequest, reject });
      child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`);
    });
  }
  const timeout = setTimeout(() => {
    rejectPending(new Error(`MCP handshake timed out: ${errors}`));
    child.kill();
  }, 20000);
  try {
    const initialized = await request('initialize', {
      protocolVersion: '2024-11-05',
      capabilities: {}, clientInfo: { name: 'crawlandroid-smoke', version: '0.1.0' },
    });
    child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' })}\n`);
    const tools = [];
    let cursor;
    do {
      const result = await request('tools/list', cursor ? { cursor } : {});
      tools.push(...result.tools);
      cursor = result.nextCursor;
    } while (cursor);
    for (const required of ['mobile_list_available_devices', 'mobile_take_screenshot',
      'mobile_list_elements_on_screen', 'mobile_click_on_screen_at_coordinates']) {
      if (!tools.some(tool => tool.name === required)) throw new Error(`Missing upstream tool: ${required}`);
    }
    console.log(`MCP handshake passed: ${initialized.serverInfo.name}; ${tools.length} tools registered.`);
    console.log('No device tools were called. This does not validate real-device compatibility.');
  } finally {
    clearTimeout(timeout);
    child.stdin.end();
    child.kill();
  }
}

try {
  const command = process.argv[2] ?? 'start';
  if (process.argv.length > 3) throw new Error('Usage: node tools/mobile-mcp/cli.mjs [start|check|smoke|configure]');
  switch (command) {
    case 'start': start(); break;
    case 'check': check(); break;
    case 'configure': configure(); break;
    case 'smoke': await smoke(); break;
    default: throw new Error(`Unknown command: ${command}`);
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
