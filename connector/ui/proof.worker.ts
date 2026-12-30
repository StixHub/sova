// Private client only. Each verification gets a fresh worker, disposed by the UI.
// The reader holds Telegram's full 64-bit request id. Only the two public
// response fields of the standard client library are returned from this worker.
import { computeSrpParams } from "@mtcute/core/utils.js";
import { WebCryptoProvider } from "@mtcute/web";
import Long from "long";

const GROUP =
  "02f85e7687fc6f33ba678226a963b3c8a191b47c890cf30debe17c1d623b5af1";
function bytes(s: string, limit: number) {
  if (
    typeof s !== "string" ||
    !/^([a-f0-9]{2})+$/.test(s) ||
    s.length > 2 * limit
  )
    throw Error();
  return Uint8Array.from(s.match(/../g)!, (part) => parseInt(part, 16));
}
function hex(bytes: Uint8Array) {
  return Array.from(bytes, (v) => v.toString(16).padStart(2, "0")).join("");
}

self.onmessage = async ({ data }) => {
  try {
    // The managed build is tied to one HTTPS origin at build time.
    // Local distributions keep their original loopback-only boundary.
    const expectedOrigin =
      import.meta.env.MODE === "managed"
        ? self.location.protocol === "https:" &&
          self.location.origin === import.meta.env.VITE_SOVA_CONNECT_ORIGIN
        : self.location.hostname === "127.0.0.1";
    if (!expectedOrigin || !self.isSecureContext) throw Error();
    const { challenge, value } = data;
    const { g, salt1, salt2 } = challenge;
    const p = bytes(challenge.p, 256);
    const remote = bytes(challenge.B, 256);
    const srpB = new Uint8Array(256);
    srpB.set(remote, srpB.length - remote.length);
    // Pin the standard Telegram group accepted by Telethon. Reject malformed
    // inputs before invoking the library. Unknown groups fail closed.
    if (
      p.length !== 256 ||
      ![3, 4, 5, 7].includes(g) ||
      hex(new Uint8Array(await crypto.subtle.digest("SHA-256", p))) !== GROUP ||
      !srpB.some((v) => v !== 0) ||
      hex(srpB) >= hex(p) ||
      typeof value !== "string" ||
      !value.length
    )
      throw Error();
    const provider = new WebCryptoProvider();
    await provider.initialize();
    const check = await computeSrpParams(
      provider,
      {
        _: "account.password",
        hasPassword: true,
        currentAlgo: {
          _: "passwordKdfAlgoSHA256SHA256PBKDF2HMACSHA512iter100000SHA256ModPow",
          g,
          p,
          salt1: bytes(salt1, 128),
          salt2: bytes(salt2, 128),
        },
        srpB,
        srpId: Long.ONE,
        newAlgo: { _: "passwordKdfAlgoUnknown" },
        newSecureAlgo: { _: "securePasswordKdfAlgoUnknown" },
        secureRandom: new Uint8Array(),
      },
      value,
    );
    if (check.A.length !== 256 || check.M1.length !== 32) throw Error();
    self.postMessage({ A: hex(check.A), M1: hex(check.M1) });
  } catch {
    self.postMessage(null);
  }
};
