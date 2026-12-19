# StockModel 公共入口（Netlify 反代）

这个目录只做一件事：把 Netlify 上的免费域名整体反代到 quant 上的平台。

```
https://<站点名>.netlify.app/*  ->  https://quant.tail6a6cc8.ts.net/*
```

上游是 Tailscale Funnel，接受任意 Host，所以 Netlify 只做透明转发；HTTPS 证书由
Netlify 免费签发，quant 侧不需要公网 IP、不需要开端口。

## 重新部署

```bash
NETLIFY_AUTH_TOKEN=<你的 token> \
  npx --yes netlify-cli deploy --prod --dir deploy/netlify --site <site-id>
```

## 修改上游

改 `_redirects`（和 `netlify.toml`）里的目标域名，然后重新部署即可。
平台换了公网入口（例如以后有了自己的域名）时，只需要改这一处。
