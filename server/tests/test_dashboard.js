// Run with installed Node: node --test server/tests/test_dashboard.js
// Executes the shipped dashboard functions with a small DOM and API boundary;
// no browser/network, external packages, timers or production state are used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

function dashboard() {
    const ids = new Map();
    class Element {
        constructor(tag = 'div') {
            this.tagName = tag; this.children = []; this.attributes = {}; this.dataset = {};
            this.listeners = {}; this.className = ''; this.style = {}; this.hidden = false;
            this.disabled = false; this.value = ''; this._text = '';
            this.classList = {
                add: (...names) => { this.className = [...new Set([...this.className.split(' ').filter(Boolean), ...names])].join(' '); },
                remove: (...names) => { this.className = this.className.split(' ').filter(x => !names.includes(x)).join(' '); },
                toggle: (name, value) => {
                    const on = value ?? !this.className.split(' ').includes(name);
                    this.classList[on ? 'add' : 'remove'](name); return on;
                },
            };
        }
        set textContent(value) { this._text = String(value); this.children = []; }
        get textContent() { return this._text + this.children.map(x => x instanceof Element ? x.textContent : x).join(''); }
        setAttribute(name, value) { this.attributes[name] = String(value); if (name === 'id') ids.set(String(value), this); }
        getAttribute(name) { return this.attributes[name] ?? null; }
        addEventListener(name, callback) { (this.listeners[name] ??= []).push(callback); }
        async click() { for (const fn of this.listeners.click || []) await fn({ currentTarget: this, target: this }); }
        append(...nodes) {
            for (const node of nodes) {
                if (node instanceof Element) {
                    if (node.parent) node.parent.children = node.parent.children.filter(x => x !== node);
                    node.parent = this;
                }
                this.children.push(node);
            }
        }
        replaceChildren(...nodes) { this.children = []; this._text = ''; this.append(...nodes); }
        replaceWith(node) { if (this.attributes.id) ids.set(this.attributes.id, node); }
        showModal() { this.open = true; }
        close() { this.open = false; }
        focus() {}
        querySelectorAll(selector) {
            const all = this.children.flatMap(x => x instanceof Element ? [x, ...x.querySelectorAll('*')] : []);
            if (selector === '*') return all;
            if (selector.startsWith('.')) return all.filter(x => x.className.split(' ').includes(selector.slice(1)));
            return all.filter(x => x.tagName === selector);
        }
        querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    }
    const element = id => { if (!ids.has(id)) ids.set(id, new Element()); return ids.get(id); };
    const document = {
        createElement: tag => new Element(tag), activeElement: null,
        querySelector(selector) {
            assert.match(selector, /^#[\w-]+$/); return element(selector.slice(1));
        },
        querySelectorAll(selector) {
            const match = /^(#[\w-]+) (.+)$/.exec(selector);
            return match ? this.querySelector(match[1]).querySelectorAll(match[2]) : [];
        },
        addEventListener() {},
    };
    const context = vm.createContext({ document, Node: Element, window: {}, location: { origin: 'http://localhost:8000' },
        performance: { now: () => 0 }, Image: class {}, setTimeout() {}, setInterval() {}, console, URL });
    const html = fs.readFileSync(path.join(__dirname, '../templates/index.html'), 'utf8');
    const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x => x[1]).find(x => x.includes("'use strict'"));
    assert.ok(script, 'dashboard application script exists');
    vm.runInContext(script.replace(/\ninit\(\);\s*$/, '\n'), context);
    const run = source => vm.runInContext(source, context);
    const model = {
        scenes: ['system', 'notifications', 'agent', 'digest'].map(id => ({ id,
            name: { system: 'System Info', notifications: 'Notifications', agent: 'Agent Board', digest: 'AI Digest' }[id],
            description: '', config: { enabled: ['system', 'notifications'].includes(id), settings: {} }, settings_schema: [] })),
        manager: { rotation_order: ['system'], rotation_enabled: true, rotation_interval: 60, enabled_scenes: ['system'], next_scene: 'system' },
        display: {},
    };
    const requests = [];
    context.boundary = async (endpoint, options = {}) => {
        const body = options.json === undefined ? undefined : JSON.parse(JSON.stringify(options.json));
        if (options.method === 'PATCH') {
            requests.push({ endpoint, body });
            const id = endpoint.split('/')[1];
            const scene = model.scenes.find(x => x.id === id);
            if ('enabled' in body) scene.config.enabled = body.enabled;
            if ('in_rotation' in body) {
                if (body.in_rotation && !model.manager.rotation_order.includes(id)) model.manager.rotation_order.push(id);
                if (!body.in_rotation) model.manager.rotation_order = model.manager.rotation_order.filter(x => x !== id);
            }
        } else if (options.method === 'PUT') {
            requests.push({ endpoint, body }); model.manager.rotation_order = body;
        }
        model.manager.enabled_scenes = model.manager.rotation_order.filter(id => model.scenes.find(x => x.id === id).config.enabled);
        model.scenes.forEach(scene => { scene.in_rotation = model.manager.rotation_order.includes(scene.id); });
        return JSON.parse(JSON.stringify(model));
    };
    run('api = boundary; renderStats = () => {}; selectSegment = () => {};');
    const find = (root, label) => [root, ...root.querySelectorAll('*')].find(x => x.getAttribute('aria-label') === label);
    return { run, element, model, requests, find };
}

test('row controls separate membership/enabled and reorder preserves omitted scenes', async () => {
    const ui = dashboard();
    await ui.run('refreshScenes()');
    assert.match(ui.element('sceneList').textContent, /Enabled/);
    assert.match(ui.element('sceneList').textContent, /Included/);
    const notification = ui.find(ui.element('sceneList'), 'Include Notifications in rotation');
    assert.equal(notification.getAttribute('aria-checked'), 'false');
    await ui.find(ui.element('sceneList'), 'Include Agent Board in rotation').click();
    assert.deepEqual(ui.requests[0], { endpoint: 'scenes/agent', body: { in_rotation: true } });
    assert.deepEqual(ui.model.manager.rotation_order, ['system', 'agent']);
    assert.equal(ui.element('scenesSub').textContent, '1 of 4 in rotation');
    await ui.find(ui.element('sceneList'), 'Enable Agent Board').click();
    assert.deepEqual(ui.requests[1], { endpoint: 'scenes/agent', body: { enabled: true } });
    assert.equal(ui.element('scenesSub').textContent, '2 of 4 in rotation');
    assert.match(ui.element('rotationSub').textContent, /through 2 scenes/);
    const rows = ui.element('sceneList').children;
    ui.element('sceneList').replaceChildren(...['agent', 'notifications', 'system', 'digest'].map(id => rows.find(x => x.dataset.id === id)));
    await ui.run('saveOrder()');
    assert.deepEqual(ui.requests.at(-1), { endpoint: 'rotation/order', body: ['agent', 'system'] });
    assert.deepEqual(ui.model.manager.rotation_order, ['agent', 'system']);
});

test('settings dialog saves membership separately and excludes unrelated scenes', async () => {
    const ui = dashboard();
    await ui.run('refreshScenes()');
    ui.run("openScene('agent')");
    const include = ui.find(ui.element('sheetBody'), 'Include Agent Board in rotation');
    const enable = ui.find(ui.element('sheetBody'), 'Enable Agent Board');
    assert.ok(include); assert.ok(enable);
    await include.click(); await enable.click();
    await ui.run('saveSheet(null)');
    assert.deepEqual(ui.requests.at(-1), { endpoint: 'scenes/agent', body: { enabled: true, in_rotation: true, settings: {} } });
    assert.deepEqual(ui.model.manager.rotation_order, ['system', 'agent']);
    await ui.run('refreshScenes()');
    ui.run("openScene('agent')");
    await ui.find(ui.element('sheetBody'), 'Include Agent Board in rotation').click();
    await ui.run('saveSheet(null)');
    assert.deepEqual(ui.model.manager.rotation_order, ['system']);
    assert.equal(ui.model.scenes.find(x => x.id === 'agent').config.enabled, true);
});

test('notification status and explicit enable action honor membership and hold policy', async () => {
    const ui = dashboard();
    await ui.run('refreshScenes()');
    ui.run('state.unread = 2; renderNotifOff(); setupNotifications();');
    assert.equal(ui.element('notifOff').hidden, false);
    assert.match(ui.element('notifSub').textContent, /outside.*rotation/i);
    await ui.element('notifEnable').click();
    assert.deepEqual(ui.requests.at(-1), { endpoint: 'scenes/notifications', body: { enabled: true, in_rotation: true } });
    assert.deepEqual(ui.model.manager.rotation_order, ['system', 'notifications']);
    assert.equal(ui.element('notifOff').hidden, true);
    assert.match(ui.element('notifSub').textContent, /only high/i);
    assert.match(ui.element('notifSub').textContent, /manual hold/i);
    assert.doesNotMatch(ui.element('notifSub').textContent, /until read|instead of the other scenes/i);
});
