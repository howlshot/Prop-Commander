# Cloudflare Access Deployment Notes

Prop Commander is designed as a private app behind Cloudflare Tunnel and Cloudflare Access.

## MVP Shape

- Local app origin: `http://127.0.0.1:8000`
- FastAPI serves `/api` endpoints and can serve the built React app for one-origin deployment.
- Cloudflare Access handles identity and one-time PIN access.
- The Codex bridge remains bound to `127.0.0.1` and is never exposed by the tunnel.

## Tunnel Sketch

```bash
cloudflared tunnel create prop-commander
cloudflared tunnel route dns prop-commander props.yourdomain.com
cloudflared tunnel run prop-commander
```

Configure the tunnel public hostname to forward to `http://127.0.0.1:8000`.

In Cloudflare Zero Trust, create a self-hosted Access application for the hostname and allow only approved email addresses.

