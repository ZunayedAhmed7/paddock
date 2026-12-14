import {test} from "node:test";
import assert from "node:assert/strict";
import {fitSlots, legacySlots, slotCapacity} from "../web/session-slots.mjs";

test("new cars get five slots without filling unused capacity", () => {
  assert.deepEqual(fitSlots(["a", "b"], {}, 18).slots, {a:5, b:5});
});
test("largest allocations are reduced, with later cars breaking ties", () => {
  const fitted = fitSlots(["a", "b", "c", "d"], {}, 18);
  assert.deepEqual(fitted.slots, {a:5, b:5, c:4, d:4});
  assert.deepEqual(fitted.adjustments, [{car:"c", before:5, after:4}, {car:"d", before:5, after:4}]);
  assert.deepEqual(fitSlots(["a", "b", "c"], {a:10, b:2, c:5}, 12).slots, {a:5, b:2, c:5});
});
test("direct edits preserve the requested car and fit the others", () => {
  assert.deepEqual(fitSlots(["a", "b"], {a:7, b:5}, 10, "a").slots, {a:7, b:3});
  assert.deepEqual(fitSlots(["a", "b"], {a:99, b:5}, 10, "a").slots, {a:9, b:1});
});
test("track changes retain every car with at least one slot", () => {
  assert.deepEqual(fitSlots(["a", "b", "c"], {a:8, b:5, c:5}, 3).slots, {a:1, b:1, c:1});
  assert.throws(() => fitSlots(["a", "b"], {}, 1), /at least 2 pits/);
});
test("removing a car retains the remaining allocations", () => {
  assert.deepEqual(fitSlots(["a", "c"], {a:3, b:5, c:4}, 18).slots, {a:3, c:4});
});
test("invalid counts are rejected without partial correction", () => {
  for (const count of [0, -1, 1.5, NaN, Infinity, "5", null]) {
    assert.throws(() => fitSlots(["a"], {a:count}, 18), /whole number/);
  }
  assert.throws(() => fitSlots(Array.from({length:13}, (_, i) => String(i)), {}, 24), /at most 12/);
});
test("valid car IDs that match object properties still receive default slots", () => {
  const slots = fitSlots(["constructor", "__proto__"], {}, 18).slots;
  assert.equal(slots.constructor, 5);
  assert.equal(slots.__proto__, 5);
});
test("pit capacity and application limit agree", () => {
  for (const value of [null, undefined, 0, -1, "18"]) assert.equal(slotCapacity(value), 24);
  assert.equal(slotCapacity(18), 18);
  assert.equal(slotCapacity(100), 24);
});
test("legacy allocation preserves round-robin counts", () => {
  assert.deepEqual(legacySlots(["a", "b", "c"], 8), {a:3, b:3, c:2});
  assert.deepEqual(legacySlots([], 0), {});
});
test("fitting is deterministic, bounded, and idempotent across capacities", () => {
  for (let capacity = 1; capacity <= 24; capacity++) {
    for (let size = 1; size <= Math.min(capacity, 12); size++) {
      const cars = Array.from({length:size}, (_, index) => `car${index}`);
      const counts = Object.fromEntries(cars.map((car, index) => [car, index % 3 + 5]));
      const result = fitSlots(cars, counts, capacity).slots;
      assert.ok(Object.values(result).every((count) => count >= 1));
      assert.ok(Object.values(result).reduce((sum, count) => sum + count, 0) <= capacity);
      assert.deepEqual(fitSlots(cars, result, capacity).slots, result);
    }
  }
});
