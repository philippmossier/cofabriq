import { defineConfig } from "orval";

// The client is generated from the API's schema (`cofabriq openapi`), never
// written by hand: a changed response model fails `tsc` here. Every call goes
// through `apiFetch` (src/lib/api-fetch.ts, outside the folder `clean`
// empties): a non-2xx answer throws, so a hook returns the data itself and an
// error is an error.
export default defineConfig({
  cofabriq: {
    input: "./openapi.json",
    output: {
      target: "./src/api/generated.ts",
      client: "react-query",
      httpClient: "fetch",
      mode: "single",
      clean: true,
      override: {
        mutator: { path: "./src/lib/api-fetch.ts", name: "apiFetch" },
        fetch: { includeHttpResponseReturnType: false },
      },
    },
  },
});
