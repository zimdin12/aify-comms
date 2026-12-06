// List the SDK's public tool definitions without starting a bridge or calling a tool.
import { jsToolClient } from "./replay.mjs";

const client = await jsToolClient("http://127.0.0.2:1");
try {
  console.log(JSON.stringify((await client.listTools()).tools));
} finally {
  await client.close();
}
