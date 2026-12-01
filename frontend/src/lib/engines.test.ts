import { describe, expect, it } from "vitest";

import { authHiddenFields, queryKind, queryLabel } from "./engines";

describe("query labelling", () => {
  it("tells SQL from API requests", () => {
    expect(queryKind('SELECT COUNT(*) FROM "orders" LIMIT 1001')).toBe("sql");
    expect(queryKind("WITH x AS (SELECT 1) SELECT * FROM x")).toBe("sql");
    expect(queryKind("DELETE FROM orders")).toBe("sql");
    expect(queryKind("GET /repos/acme/api/pulls?state=open")).toBe("request");
    expect(queryKind("DELETE /v1/orders/1")).toBe("request");
    expect(queryKind('tools/call search_issues {"q":"bug"}')).toBe("request");
    expect(queryKind("db.orders.aggregate([{\"$match\":{}}])")).toBe("request");
    expect(queryKind(null)).toBe("request");
  });

  it("labels the disclosure by what ran", () => {
    expect(queryLabel(["SELECT 1"])).toBe("SQL");
    expect(queryLabel(["GET /x", "tools/call a {}"])).toBe("Request");
    expect(queryLabel(["SELECT 1", "GET /x"])).toBe("Query");
  });
});

describe("authHiddenFields", () => {
  it("hides credentials that don't apply to the auth type", () => {
    const basic = authHiddenFields({ auth_type: "basic" });
    expect([...basic.secret].sort()).toEqual(["api_key", "token"]);
    expect(basic.config.has("api_key_name")).toBe(true);
    expect(authHiddenFields({ auth_type: "api_key_header" }).config.has("api_key_name")).toBe(false);
    expect(authHiddenFields({}).secret.size).toBe(0);
  });
});
