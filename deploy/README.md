# RaahGo Production Deployment (Nginx + systemd)

Replace the placeholders in `deploy/nginx/raahgo.conf` and `deploy/systemd/*.service` before installing:
- `yourdomain.com` → your real domain
- `/var/www/RaahGo` → your project path on the server
- `User=ubuntu` → your Linux username

## 1. Run migrations, collectstatic & build frontends
```bash
cd /var/www/RaahGo
./start.sh migrate

(cd frontend/customer-frontend && npm install && npm run build)
(cd frontend/driver-frontend && npm install && npm run build)
(cd frontend/admin-frontend && npm install && npm run build)
```

## 2. Install and start systemd services
```bash
sudo cp deploy/systemd/raahgo-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now raahgo-web raahgo-matching raahgo-outbox
sudo systemctl status raahgo-web raahgo-matching raahgo-outbox
```

Check logs anytime:
```bash
sudo journalctl -u raahgo-web -f
sudo journalctl -u raahgo-matching -f
sudo journalctl -u raahgo-outbox -f
```

## 3. Configure Nginx
```bash
sudo cp deploy/nginx/raahgo.conf /etc/nginx/sites-available/raahgo
sudo ln -s /etc/nginx/sites-available/raahgo /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

## 4. Enable HTTPS (Let's Encrypt / Certbot)
```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx \
  -d yourdomain.com \
  -d www.yourdomain.com \
  -d driver.yourdomain.com \
  -d admin.yourdomain.com \
  -d api.yourdomain.com
```

## 5. Firewall (UFW)
```bash
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
```

## 6. Updating after a `git pull`
```bash
cd /var/www/RaahGo
git pull
source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate --noinput
python manage.py collectstatic --noinput
sudo systemctl restart raahgo-web raahgo-matching raahgo-outbox

(cd frontend/customer-frontend && npm install && npm run build)
(cd frontend/driver-frontend && npm install && npm run build)
(cd frontend/admin-frontend && npm install && npm run build)
```
