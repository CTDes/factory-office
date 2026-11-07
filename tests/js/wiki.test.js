/* The whiteboard: which wiki state a room shows and where it can be clicked. */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const M = require(path.join(__dirname, "..", "..", "src", "factory_office", "web", "model.js"));

test("wiki_state_from_the_office_list", () => {
  const wikis = [
    { repo: "o/ready", built: true, building: false, error: null },
    { repo: "o/stale", built: true, building: false, error: "quartz exploded" },
    { repo: "o/busy", built: true, building: true, error: null },
    { repo: "o/broken", built: false, building: false, error: "no site builder" },
    { repo: "o/empty", built: false, building: false, error: null }
  ];
  assert.equal(M.wikiState(wikis, "o/ready"), "ready");
  assert.equal(M.wikiState(wikis, "o/stale"), "stale");
  assert.equal(M.wikiState(wikis, "o/busy"), "building");
  assert.equal(M.wikiState(wikis, "o/broken"), "error");
  assert.equal(M.wikiState(wikis, "o/empty"), "none");
  assert.equal(M.wikiState(wikis, "o/missing"), "none");
  assert.equal(M.wikiState(null, "o/ready"), "none");
});

test("wiki_openable_only_with_a_site", () => {
  assert.deepEqual(["ready", "stale", "building", "error", "none"].map(M.wikiOpenable), [true, true, false, false, false]);
});

test("wiki_whiteboard_hit_box_is_on_the_human_wall", () => {
  const b = M.WHITEBOARD;
  assert.ok(b.x >= 264 && b.x + b.w <= 298, "inside the human corner, left of the alarm light");
  assert.ok(b.y + b.h <= 15, "above the HUMAN label");
  assert.ok(M.onWhiteboard(b.x + 3, b.y + 3));
  assert.ok(!M.onWhiteboard(M.SEATS.boss.x, M.SEATS.boss.y));
  assert.ok(!M.onWhiteboard(b.x - 5, b.y));
});
