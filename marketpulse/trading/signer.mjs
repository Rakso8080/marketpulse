// Minimal Solana signer used by the local Python service.
//
// The Python process never holds the plaintext secret: this child receives an
// AES-256-GCM blob and a key from the macOS Keychain, signs one transaction, and
// exits. It prints only the public address or the signed transaction.
import { createCipheriv, createDecipheriv, randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { Keypair, VersionedTransaction } from "@solana/web3.js";

function encrypt(plain, keyHex) {
  const key = Buffer.from(keyHex, "hex");
  if (key.length !== 32) throw new Error("encryption key must be 32 bytes");
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", key, iv);
  const data = Buffer.concat([cipher.update(plain), cipher.final()]);
  return {
    version: 1,
    iv: iv.toString("base64"),
    tag: cipher.getAuthTag().toString("base64"),
    data: data.toString("base64"),
  };
}

function decrypt(payload, keyHex) {
  const key = Buffer.from(keyHex, "hex");
  if (key.length !== 32) throw new Error("encryption key must be 32 bytes");
  const decipher = createDecipheriv("aes-256-gcm", key, Buffer.from(payload.iv, "base64"));
  decipher.setAuthTag(Buffer.from(payload.tag, "base64"));
  return Buffer.concat([
    decipher.update(Buffer.from(payload.data, "base64")),
    decipher.final(),
  ]);
}

function main() {
  const input = JSON.parse(readFileSync(0, "utf8"));
  if (input.command === "new") {
    const keypair = Keypair.generate();
    const secret = Buffer.from(keypair.secretKey);
    const result = {
      address: keypair.publicKey.toBase58(),
      encrypted: encrypt(secret, input.encryptionKeyHex),
    };
    process.stdout.write(JSON.stringify(result));
    return;
  }
  if (input.command === "sign") {
    const secret = decrypt(input.encrypted, input.encryptionKeyHex);
    const keypair = Keypair.fromSecretKey(new Uint8Array(secret));
    const transaction = VersionedTransaction.deserialize(
      Buffer.from(input.transaction, "base64")
    );
    transaction.sign([keypair]);
    process.stdout.write(
      JSON.stringify({
        address: keypair.publicKey.toBase58(),
        signedTransaction: Buffer.from(transaction.serialize()).toString("base64"),
      })
    );
    return;
  }
  throw new Error("unknown signer command");
}

try {
  main();
} catch (error) {
  process.stderr.write(String(error && error.message ? error.message : error));
  process.exit(1);
}
