"use strict";
/**
 * checkin — 命令行参数（FC-9）。
 *
 * 支持的参数：
 *   --data=<目录>     数据目录（配置/历史/日志），等价环境变量 CHECKIN_DATA_DIR
 *   --socket=<路径>   HTTP unix socket 路径，等价环境变量 CHECKIN_SOCKET
 *   --log=<路径>      app.log 的绝对/相对路径（默认 <数据目录>/app.log）
 * 也支持 `--key value` 这种空格分隔写法。
 * 优先级：命令行 > 环境变量 > 默认路径。
 */
const path = require("path");

function parseArgv(argv) {
  const out = Object.create(null);
  const list = Array.isArray(argv) ? argv.slice(2) : [];
  for (let i = 0; i < list.length; i += 1) {
    const a = list[i];
    if (typeof a !== "string" || a.indexOf("--") !== 0) continue;
    const eq = a.indexOf("=");
    if (eq > 2) {
      out[a.slice(2, eq)] = a.slice(eq + 1);
      continue;
    }
    const key = a.slice(2);
    const next = list[i + 1];
    if (next && next.indexOf("--") !== 0) {
      out[key] = next;
      i += 1;
    } else {
      out[key] = true;
    }
  }
  return out;
}

function resolvePaths(argv, env, serverDir) {
  const args = parseArgv(argv);
  const envObj = env || {};
  const defaultData = path.join(serverDir, "..", "..", "..", "@appdata", "checkin");
  const dataDir = (typeof args.data === "string" && args.data) || envObj.CHECKIN_DATA_DIR || defaultData;
  const socketPath = (typeof args.socket === "string" && args.socket) || envObj.CHECKIN_SOCKET || path.join(serverDir, "..", "app.sock");
  const logPath = (typeof args.log === "string" && args.log) ? path.resolve(args.log) : path.join(dataDir, "app.log");
  return{  dataDir, socketPath, logPath, args };
}

module.exports ={  parseArgv, resolvePaths };
