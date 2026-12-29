const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.join(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8').replace(/\r\n/g, '\n');
const workflow = read('.github/workflows/deploy.yml');
const [build, publish] = workflow.split('\n  publish:\n');
assert(publish && build.includes('run: npm test') && build.includes('run: node build.js'));
assert(!build.includes('secrets.'));
assert.match(workflow, /permissions:\n  contents: read\n/);
assert.match(publish, /needs: build\n    environment: production/);
assert(publish.includes("github.ref == 'refs/heads/main'"));
assert(publish.includes("github.event_name == 'workflow_dispatch'"));
assert(publish.includes('commits/main') && publish.includes('ops/publish.py --check-scope'));
assert(workflow.includes('cancel-in-progress: false'));
assert.equal(workflow.match(/persist-credentials: false/g).length, 2);
for (const line of workflow.split('\n').filter(line => line.includes('uses:'))) {
  assert.match(line, /^ +\- uses: actions\/(checkout|setup-node)@[0-9a-f]{40} /);
}
assert.deepEqual([...workflow.matchAll(/secrets\.(\w+)/g)].map(x => x[1]),
  ['ZONGHUIN_DEPLOY_KEY', 'ZONGHUIN_HOST_KEY', 'ZONGHUIN_SSH_PORT']);
const client = read('ops/publish.py');
assert(client.includes("'-p', port") && client.includes("'[zonghuin.com]:' + port"));
const receiver = read('ops/receive.py');
assert.doesNotMatch(workflow + client + receiver, /appleboy|SERVER_PASSWORD|root@|ssh-keyscan|\/www\/server\/panel/);
assert(client.includes('StrictHostKeyChecking=yes') && client.includes('zhpublish@zonghuin.com'));
assert(receiver.includes("Path('/www/wwwroot/zhongzhuanzhan')"));
assert(receiver.includes("os.replace(slot / 'restore', target)"));
assert(receiver.includes('socket.SO_PEERCRED') && receiver.includes('os.O_NOFOLLOW'));
assert(receiver.includes("require(mode in MODES") && receiver.includes('signal.alarm(900)'));
assert(receiver.includes("digest(MANIFEST) == BATCH"));
assert(receiver.includes('dc76a2806c9fa3a40f0433096b10417c569575ad4d41bda00db84741cb8ec87d'));
assert(publish.includes('a91f413842c156235e6c24c72d5377b524fbbb24'));
assert(build.includes('ops/publish.py --digest') && publish.includes('ops/publish.py --digest'));
assert(publish.includes('needs.build.outputs.digest'));
assert(!publish.includes('--window'));
assert(client.indexOf('verify(NEW)') > 0);
assert(client.indexOf('verify(NEW)') < client.indexOf("proc.stdin.write(b'CONFIRM"));
console.log('Restricted deployment workflow verified.');
