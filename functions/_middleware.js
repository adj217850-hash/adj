// Attack-detection middleware for hextech-cheatsheet Pages site.
// Logs hits to KV binding SECURITY_LOG (if bound); always passes through.
const RULES = [
  ["SQL注入", /(union\s+select|or\s+1=1|information_schema|sleep\(|benchmark\(|'--)/i],
  ["XSS攻击", /(<script|onerror=|onload=|javascript:)/i],
  ["目录穿越/敏感文件", /(\.\.\/|\/etc\/passwd|\/etc\/shadow|\.env|\.git\/config|wp-config\.php)/i],
  ["命令执行/Webshell", /(webshell\.php|[?&]cmd=|system\(|eval\(|base64_decode|\/bin\/sh)/i],
  ["扫描器探测", /(sqlmap|nikto|nmap|gobuster|dirbuster|masscan|acunetix)/i],
];

export async function onRequest(context) {
  const { request, env, next, waitUntil } = context;
  try {
    const url = new URL(request.url);
    let target = url.pathname + url.search;
    try { target = decodeURIComponent(target); } catch (e) {}
    const ua = request.headers.get("user-agent") || "";
    const haystack = target + " " + ua;
    for (const [name, re] of RULES) {
      if (re.test(haystack)) {
        const ip = request.headers.get("cf-connecting-ip") || "unknown";
        const entry = JSON.stringify({
          time: new Date().toISOString(),
          rule: name,
          ip,
          country: (request.cf && request.cf.country) || "",
          method: request.method,
          url: request.url.slice(0, 500),
          ua: ua.slice(0, 200),
        });
        console.log("[security]", entry);
        if (env && env.SECURITY_LOG) {
          const key = `${Date.now()}:${ip}:${Math.random().toString(36).slice(2, 8)}`;
          waitUntil(env.SECURITY_LOG.put(key, entry, { expirationTtl: 60 * 60 * 24 * 90 }));
        }
        break;
      }
    }
  } catch (e) {
    // never break the site for logging
  }
  return next();
}
