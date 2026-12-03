'use strict';
// Exercise the real browser-side refresh path with a minimal DOM and fake HTTP responses.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Element {
  constructor() { this.children = []; this.attributes = {}; this.dataset = {}; this.textContent = ''; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(k, v) { this.attributes[k] = v; }
  removeAttribute(k) { delete this.attributes[k]; }
  contains(element) { return this === element || this.children.some((child) => child.contains && child.contains(element)); }
  querySelectorAll() { return []; }
}
const elements = new Map();
const document = {
  getElementById(id) { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); },
  createElement() { return new Element(); },
  createTextNode(text) { return { textContent: text }; },
  querySelectorAll() { return []; }, activeElement: null
};
let fail = false;
let address = '192.0.2.1';
const context = vm.createContext({ document, location: { pathname: '/connections' }, AbortController, setTimeout, clearTimeout, console,
  fetch: async (path) => {
    if (fail) throw Error('Network error');
    return { ok: true, json: async () => path === '/api/alerts' ? [] : { ssh: { status: 'available', active: [{address}], history: [] } } };
  }
});
const source = fs.readFileSync('web/static/app.js', 'utf8').split('\nrestoreSession();')[0];
vm.runInContext(source, context);
vm.runInContext("csrf = 'test-session'", context);
(async () => {
  const button = document.getElementById('refresh-connections');
  document.activeElement = button;
  await button.onclick();
  const list = document.getElementById('active-connections');
  assert.equal(list.children[0].dataset.address, '192.0.2.1');
  assert.match(document.getElementById('connections-refresh-state').textContent, /^Updated /);
  address = '192.0.2.2';
  await button.onclick();
  assert.equal(list.children[0].dataset.address, '192.0.2.2');
  const focusedRow = list.children[0];
  document.activeElement = focusedRow;
  fail = true;
  await vm.runInContext('refresh()', context);
  assert.equal(list.children[0], focusedRow);
  assert.match(document.getElementById('connections-refresh-state').textContent, /out of date/);
  console.log('Connections refresh test passed');
})().catch((error) => { console.error(error); process.exitCode = 1; });
