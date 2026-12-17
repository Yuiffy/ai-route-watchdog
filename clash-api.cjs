const fs = require('node:fs');
const http = require('node:http');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const body = input.payload === undefined ? '' : JSON.stringify(input.payload);
const request = http.request({
  socketPath: input.socket,
  path: input.path,
  method: input.method || 'GET',
  headers: {
    Authorization: `Bearer ${input.secret || ''}`,
    Connection: 'close',
    ...(body ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) } : {})
  }
}, response => {
  const chunks = [];
  response.on('data', chunk => chunks.push(chunk));
  response.on('end', () => {
    const raw = Buffer.concat(chunks).toString('utf8');
    let data;
    try { data = JSON.parse(raw); } catch { data = raw; }
    process.stdout.write(JSON.stringify({ status: response.statusCode, data }));
  });
});
request.setTimeout(input.timeout || 25000, () => request.destroy(new Error('Controller timeout')));
request.on('error', error => { console.error(error.message); process.exitCode = 1; });
request.end(body);
