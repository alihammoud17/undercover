// Stands in for the agent's service: it remembers the claims it was asked to resume.
import { createServer } from "node:http";

const resumed: string[] = [];

createServer((request, response) => {
  const claim = /^\/claims\/([^/]+)\/resume$/.exec(request.url ?? "");
  if (request.method === "POST" && claim?.[1]) {
    resumed.push(claim[1]);
    response.writeHead(202).end();
    return;
  }
  response.writeHead(200, { "Content-Type": "application/json" });
  response.end(JSON.stringify(resumed));
}).listen(Number(process.argv[2]), "127.0.0.1");
