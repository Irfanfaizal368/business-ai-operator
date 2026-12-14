const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const test = require("node:test");

test("new prospect gets the sample area and permission, retaining the AI preference", () => {
  const fields = {
    person: {value: "Omar"}, message: {value: "Previous inquiry"},
    area: {selectedIndex: 1}, consent: {defaultChecked: true, checked: false},
    ai: {checked: false}, intake: {}, refresh: {}, reset: {}, add: {}
  };
  vm.runInNewContext(fs.readFileSync("web/desk.js", "utf8"), {
    localStorage: {getItem: () => "desk", setItem() {}},
    document: {getElementById: id => fields[id], querySelectorAll: () => []},
    fetch: () => new Promise(() => {})
  });
  fields.person.onchange();
  assert.equal(fields.area.selectedIndex, 0);
  assert.equal(fields.consent.checked, true);
  assert.match(fields.message.value, /AC filters/);
  assert.equal(fields.ai.checked, false);
});
