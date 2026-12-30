/**
 * Entry point: reads one JSON request per line from stdin, dispatches it to the
 * owning domain module, and writes exactly one JSON response per line to
 * stdout. Diagnostics (if any) go to stderr only.
 */

import * as readline from "node:readline";

import { DomainError, ERROR_CODES, errorResponse, successResponse } from "./protocol.ts";
import type { Response } from "./protocol.ts";
import { JsonSyntaxError, parseStrictJson } from "./strict_json.ts";
import { AppState } from "./state.ts";
import { buildRouter } from "./router.ts";
import type { OperationHandler } from "./router.ts";
import { asObject } from "./validation.ts";

const state = new AppState();
const routes: Map<string, OperationHandler> = buildRouter();

function handleRequestLine(line: string): Response {
  let document: unknown;
  try {
    document = parseStrictJson(line);
  } catch (error) {
    const message = error instanceof JsonSyntaxError ? error.message : "Malformed JSON request";
    return errorResponse(ERROR_CODES.invalidJson, message);
  }

  try {
    const request = asObject(document, "request");
    const op = request["op"];
    if (typeof op !== "string" || op.trim().length === 0) {
      return errorResponse(ERROR_CODES.validation, "'op' must be a non-empty string");
    }
    const handler = routes.get(op);
    if (handler === undefined) {
      return errorResponse(ERROR_CODES.unknownOperation, `Unknown operation '${op}'`);
    }
    return successResponse(handler(state, request));
  } catch (error) {
    if (error instanceof DomainError) {
      return errorResponse(error.code, error.message);
    }
    const message = error instanceof Error ? error.message : String(error);
    return errorResponse(ERROR_CODES.internal, message);
  }
}

function writeLine(text: string): Promise<void> {
  return new Promise<void>((resolve, reject) => {
    process.stdout.write(`${text}\n`, (error) => {
      if (error) {
        reject(error);
      } else {
        resolve();
      }
    });
  });
}

function drainStdout(): Promise<void> {
  return new Promise<void>((resolve) => {
    process.stdout.write("", () => resolve());
  });
}

async function main(): Promise<void> {
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    let response: Response;
    try {
      response = handleRequestLine(line);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      response = errorResponse(ERROR_CODES.internal, message);
    }
    await writeLine(JSON.stringify(response));
  }
  await drainStdout();
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`fatal: ${message}\n`);
  process.exitCode = 1;
});
