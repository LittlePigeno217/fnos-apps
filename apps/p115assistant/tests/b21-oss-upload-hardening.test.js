"use strict";

/**
 * 115 上传通道三条加固：
 *  1) endpoint 已带桶前缀就不再拼；
 *  2) SecondLevelDomainForbidden / AccessDenied 不重试，直接记原因；
 *  3) 缺少对象存储凭证 → 3 次短退避 + 明确文案。
 */

const test = require("node:test");
const assert = require("node:assert/strict");

const { U115Client, U115ApiError, httpRequestError } = require("../fnos/app/server/client");

test("endpoint 不带桶前缀 → 拼成三级域名", () => {
  const url = U115Client._ossEndpointUrl("https://oss-cn-shenzhen.aliyuncs.com", "fhnfile");
  assert.equal(url, "https://fhnfile.oss-cn-shenzhen.aliyuncs.com");
});

test("endpoint 已带桶前缀 → 不再重复拼", () => {
  const url = U115Client._ossEndpointUrl("https://fhnfile.oss-cn-shenzhen.aliyuncs.com", "fhnfile");
  assert.equal(url, "https://fhnfile.oss-cn-shenzhen.aliyuncs.com", "不能变成 桶.桶.域名");
  // URL 解析会把主机名统一成小写，这里验的是「不再重复拼」而不是保留大小写
  const upper = U115Client._ossEndpointUrl("https://FhnFile.oss-cn-shenzhen.aliyuncs.com", "fhnfile");
  assert.equal(upper, "https://fhnfile.oss-cn-shenzhen.aliyuncs.com", "大小写不同也应认出来");
});

test("SecondLevelDomainForbidden → 定性为策略错误且不重试", () => {
  const err = httpRequestError("POST", "https://oss-cn-shenzhen.aliyuncs.com/fhnfile/x?", 403, {
    data: "<Error><Code>SecondLevelDomainForbidden</Code><Message>The bucket you are attempting to access must be addressed using OSS third level domain.</Message></Error>",
  });
  assert.equal(err.noRetry, true, "必须标记不重试");
  assert.match(err.message, /桶名\.域名|三级域名|升级到最新版本/, "文案要说清原因和出路");
});

test("AccessDenied（对象存储侧）同样不重试", () => {
  const err = httpRequestError("PUT", "https://fhnfile.oss-cn-shenzhen.aliyuncs.com/x?uploadId=1", 403, {
    data: "<Error><Code>AccessDenied</Code><Message>Access denied</Message></Error>",
  });
  assert.equal(err.noRetry, true);
  assert.match(err.message, /签名|重新登录/, "文案要提示怎么办");
});

test("普通 403（非 OSS 策略码）不误判成不重试", () => {
  const err = httpRequestError("GET", "https://api.115.com/open/upload/get_token", 403, { data: "forbidden" });
  assert.notEqual(err.noRetry, true);
});

test("_retryWithDelay 遇到 noRetry 直接抛出，不做退避", async () => {
  const client = new U115Client({ cookie: "" });
  let calls = 0;
  const boom = new U115ApiError("策略拒绝");
  boom.noRetry = true;
  await assert.rejects(client._retryWithDelay(async () => { calls += 1; throw boom; }, 5), /策略拒绝/);
  assert.equal(calls, 1, "只调一次，不许退避重试");
});

test("缺少对象存储凭证：短退避 3 次后给出明确文案", async () => {
  const client = new U115Client({ cookie: "" });
  let calls = 0;
  client._request = async () => { calls += 1; return { data: { AccessKeyId: "ak" } }; };
  client._responseData = (payload) => payload.data;
  const t0 = Date.now();
  await assert.rejects(client._getUploadToken(), (err) => {
    assert.match(err.message, /未返回对象存储凭证/, "要说明发生了什么");
    assert.match(err.message, /重试 3 次/, "要说明重试过");
    assert.match(err.message, /账号权限受限|临时异常/, "要给出可能原因");
    return true;
  });
  assert.equal(calls, 4, "首次 + 3 次重试");
  assert.ok(Date.now() - t0 >= 2500, "确实做了短退避，而不是空转");
});

