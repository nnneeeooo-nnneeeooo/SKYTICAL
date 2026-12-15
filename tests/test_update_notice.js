'use strict';
const assert = require('node:assert/strict');
const {unread, KEY} = require('../static/update-notice.js');
assert.equal(unread('edition-a', null), true);
assert.equal(unread('edition-a', 'edition-a'), false);
assert.equal(unread('edition-b', 'edition-a'), true);
assert.equal(unread('', 'edition-a'), false);
assert.equal(KEY, 'skytical:update-notice:read:v1');
console.log('test_update_notice: OK');
