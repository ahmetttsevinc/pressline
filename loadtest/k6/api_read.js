// Read-load test for the two heaviest read endpoints of the PressLine API.
//
// Optional (PRD stretch goal); not part of CI. Run against a local stack:
//
//   k6 run loadtest/k6/api_read.js
//   k6 run -e BASE_URL=http://localhost:8000 -e USERNAME=operator -e PASSWORD='operator123!' \
//          -e VUS=20 -e DURATION=1m loadtest/k6/api_read.js
//
// Each virtual user logs in once (session cookie), then repeatedly reads the
// SPC view and one page of measurements of the seeded RELEASED batch. Logins
// are rate limited (10/min per client IP), so keep VUS below 10 or start the
// stack with PRESSLINE_WEB__RATE_LIMITS__ENABLED=false. Never point it at
// production.

import http from "k6/http";
import { check, fail } from "k6";

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const USERNAME = __ENV.USERNAME || "operator";
const PASSWORD = __ENV.PASSWORD || "operator123!";

export const options = {
  vus: Number(__ENV.VUS || 8),
  duration: __ENV.DURATION || "30s",
  // Keep each VU's session cookie across iterations (k6 clears it by default).
  noCookiesReset: true,
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{endpoint:spc}": ["p(95)<300"],
    "http_req_duration{endpoint:measurements}": ["p(95)<300"],
  },
};

const JSON_HEADERS = { "Content-Type": "application/json" };

function logIn() {
  const response = http.post(
    `${BASE_URL}/api/v1/auth/login`,
    JSON.stringify({ username: USERNAME, password: PASSWORD }),
    { headers: JSON_HEADERS, tags: { endpoint: "login" } },
  );
  if (response.status !== 200) {
    fail(`login failed with HTTP ${response.status}`);
  }
}

// Runs once: find the seeded historical batch (the oldest RELEASED one).
export function setup() {
  logIn();
  const response = http.get(`${BASE_URL}/api/v1/batches?state=RELEASED&limit=500`);
  const batches = response.json();
  if (response.status !== 200 || batches.length === 0) {
    fail("no RELEASED batch found; is the stack seeded?");
  }
  return { batchId: batches[batches.length - 1].id };
}

export default function (data) {
  // One login per virtual user; the session cookie is kept (noCookiesReset).
  if (__ITER === 0) {
    logIn();
  }
  const spc = http.get(`${BASE_URL}/api/v1/batches/${data.batchId}/spc`, {
    tags: { endpoint: "spc" },
  });
  check(spc, {
    "spc: 200": (r) => r.status === 200,
    "spc: has capability": (r) => r.status === 200 && r.json("capability") !== null,
  });

  const measurements = http.get(
    `${BASE_URL}/api/v1/batches/${data.batchId}/measurements?limit=500`,
    { tags: { endpoint: "measurements" } },
  );
  check(measurements, {
    "measurements: 200": (r) => r.status === 200,
    "measurements: full page": (r) => r.status === 200 && r.json("items").length === 500,
  });
}
