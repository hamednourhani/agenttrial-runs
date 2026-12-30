/**
 * Strict JSON parser that preserves number-literal shape information.
 *
 * `JSON.parse` silently coerces `100.0` to `100`, which hides the difference
 * between an integer literal (`100`) and a float literal (`100.0`). The
 * standing brief requires rejecting non-integer literals, so every number in
 * the parsed document is wrapped in a `NumberLiteral` that records whether the
 * raw text was a plain JSON integer literal.
 */

export class JsonSyntaxError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "JsonSyntaxError";
  }
}

export class NumberLiteral {
  readonly kind = "number_literal";
  readonly value: number;
  readonly isIntegerLiteral: boolean;

  constructor(value: number, isIntegerLiteral: boolean) {
    this.value = value;
    this.isIntegerLiteral = isIntegerLiteral;
  }
}

export type JsonObject = { [key: string]: JsonValue };
export type JsonValue = null | boolean | string | NumberLiteral | JsonValue[] | JsonObject;

const NUMBER_PATTERN = /-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/y;
const INTEGER_PATTERN = /^-?(?:0|[1-9][0-9]*)$/;
const HEX_ESCAPE_PATTERN = /^[0-9a-fA-F]{4}$/;
const MAX_DEPTH = 200;

class StrictJsonParser {
  private readonly text: string;
  private pos = 0;
  private depth = 0;

  constructor(text: string) {
    this.text = text;
  }

  parse(): JsonValue {
    this.skipWhitespace();
    const value = this.parseValue();
    this.skipWhitespace();
    if (this.pos < this.text.length) {
      throw new JsonSyntaxError(`Unexpected trailing content at position ${this.pos}`);
    }
    return value;
  }

  private skipWhitespace(): void {
    while (this.pos < this.text.length) {
      const code = this.text.charCodeAt(this.pos);
      if (code === 0x20 || code === 0x09 || code === 0x0a || code === 0x0d) {
        this.pos += 1;
      } else {
        break;
      }
    }
  }

  private enterContainer(): void {
    this.depth += 1;
    if (this.depth > MAX_DEPTH) {
      throw new JsonSyntaxError("JSON nesting is too deep");
    }
  }

  private parseValue(): JsonValue {
    if (this.pos >= this.text.length) {
      throw new JsonSyntaxError("Unexpected end of JSON input");
    }
    const ch = this.text[this.pos];
    switch (ch) {
      case "{":
        return this.parseObject();
      case "[":
        return this.parseArray();
      case '"':
        return this.parseString();
      case "t":
        return this.parseKeyword("true", true);
      case "f":
        return this.parseKeyword("false", false);
      case "n":
        return this.parseKeyword("null", null);
      default:
        if (ch === "-" || (ch >= "0" && ch <= "9")) {
          return this.parseNumber();
        }
        throw new JsonSyntaxError(`Unexpected character '${ch}' at position ${this.pos}`);
    }
  }

  private parseKeyword(word: string, value: boolean | null): boolean | null {
    if (!this.text.startsWith(word, this.pos)) {
      throw new JsonSyntaxError(`Invalid literal at position ${this.pos}`);
    }
    this.pos += word.length;
    return value;
  }

  private parseObject(): JsonObject {
    this.enterContainer();
    this.pos += 1; // consume '{'
    const result: JsonObject = Object.create(null);
    this.skipWhitespace();
    if (this.text[this.pos] === "}") {
      this.pos += 1;
      this.depth -= 1;
      return result;
    }
    for (;;) {
      this.skipWhitespace();
      if (this.text[this.pos] !== '"') {
        throw new JsonSyntaxError(`Expected object key at position ${this.pos}`);
      }
      const key = this.parseString();
      this.skipWhitespace();
      if (this.text[this.pos] !== ":") {
        throw new JsonSyntaxError(`Expected ':' at position ${this.pos}`);
      }
      this.pos += 1;
      this.skipWhitespace();
      const value = this.parseValue();
      result[key] = value;
      this.skipWhitespace();
      const separator = this.text[this.pos];
      if (separator === ",") {
        this.pos += 1;
        continue;
      }
      if (separator === "}") {
        this.pos += 1;
        break;
      }
      throw new JsonSyntaxError(`Expected ',' or '}' at position ${this.pos}`);
    }
    this.depth -= 1;
    return result;
  }

  private parseArray(): JsonValue[] {
    this.enterContainer();
    this.pos += 1; // consume '['
    const result: JsonValue[] = [];
    this.skipWhitespace();
    if (this.text[this.pos] === "]") {
      this.pos += 1;
      this.depth -= 1;
      return result;
    }
    for (;;) {
      this.skipWhitespace();
      result.push(this.parseValue());
      this.skipWhitespace();
      const separator = this.text[this.pos];
      if (separator === ",") {
        this.pos += 1;
        continue;
      }
      if (separator === "]") {
        this.pos += 1;
        break;
      }
      throw new JsonSyntaxError(`Expected ',' or ']' at position ${this.pos}`);
    }
    this.depth -= 1;
    return result;
  }

  private parseString(): string {
    this.pos += 1; // consume opening quote
    let out = "";
    for (;;) {
      if (this.pos >= this.text.length) {
        throw new JsonSyntaxError("Unterminated string literal");
      }
      const ch = this.text[this.pos];
      if (ch === '"') {
        this.pos += 1;
        return out;
      }
      if (ch === "\\") {
        this.pos += 1;
        if (this.pos >= this.text.length) {
          throw new JsonSyntaxError("Unterminated escape sequence");
        }
        const esc = this.text[this.pos];
        this.pos += 1;
        switch (esc) {
          case '"':
            out += '"';
            break;
          case "\\":
            out += "\\";
            break;
          case "/":
            out += "/";
            break;
          case "b":
            out += "\b";
            break;
          case "f":
            out += "\f";
            break;
          case "n":
            out += "\n";
            break;
          case "r":
            out += "\r";
            break;
          case "t":
            out += "\t";
            break;
          case "u": {
            const hex = this.text.slice(this.pos, this.pos + 4);
            if (!HEX_ESCAPE_PATTERN.test(hex)) {
              throw new JsonSyntaxError("Invalid unicode escape sequence");
            }
            out += String.fromCharCode(parseInt(hex, 16));
            this.pos += 4;
            break;
          }
          default:
            throw new JsonSyntaxError(`Invalid escape sequence '\\${esc}'`);
        }
        continue;
      }
      if (ch.charCodeAt(0) < 0x20) {
        throw new JsonSyntaxError("Unescaped control character in string literal");
      }
      out += ch;
      this.pos += 1;
    }
  }

  private parseNumber(): NumberLiteral {
    NUMBER_PATTERN.lastIndex = this.pos;
    const match = NUMBER_PATTERN.exec(this.text);
    if (match === null) {
      throw new JsonSyntaxError(`Invalid number literal at position ${this.pos}`);
    }
    const raw = match[0];
    this.pos += raw.length;
    const value = Number(raw);
    const isIntegerLiteral = INTEGER_PATTERN.test(raw);
    return new NumberLiteral(value, isIntegerLiteral);
  }
}

export function parseStrictJson(text: string): JsonValue {
  return new StrictJsonParser(text).parse();
}

export function isNumberLiteral(value: unknown): value is NumberLiteral {
  return value instanceof NumberLiteral;
}
