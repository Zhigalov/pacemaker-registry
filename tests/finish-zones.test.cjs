const assert = require('node:assert/strict');
const test = require('node:test');
const {finishRanges} = require('../src/pacemaker_registry/static/rating-models.js');

test('green endpoints are included only in the ten-point interval', () => {
  assert.deepEqual(finishRanges({left_bad: -60, left_good: -30, right_good: 30, right_bad: 60}), {
    excellent: 'от −30 до +30 с',
    normal: 'от −60 до −31 с и от +31 до +60 с',
    bad: 'раньше −60 с или позже +60 с',
  });
});

test('one-sided and collapsed intervals do not show phantom yellow ranges', () => {
  assert.equal(finishRanges({left_bad: -60, left_good: -15, right_good: 0, right_bad: 0}).normal,
    'от −60 до −16 с');
  assert.equal(finishRanges({left_bad: 0, left_good: 0, right_good: 7, right_bad: 8}).normal, '+8 с');
  assert.deepEqual(finishRanges({left_bad: 0, left_good: 0, right_good: 0, right_bad: 0}), {
    excellent: '0 с',
    normal: 'Зона отключена',
    bad: 'раньше 0 с или позже 0 с',
  });
});
