# Каскад RU → Германия с нуля — свой домен, XHTTP и Reality

Эту схему можно развернуть [автоустановщиком](auto-install.md): `vpn.cmd` → пункт 4. Ниже — подробная ручная настройка и объяснение каждого шага.

Гайд для человека с двумя пустыми VPS и без опыта настройки VPN. Начнём с покупки серверов и домена, установим панели 3x-ui, свяжем серверы и подключим телефон через Happ.

В результате получится такой путь трафика:

```mermaid
flowchart LR
    Phone[Телефон с Happ] -->|XHTTP + Reality, 56080| RU[VPS в России]
    RU -->|XHTTP + Reality, 58443| DE[VPS в Германии]
    DE --> Internet[Интернет]
```

Весь трафик выбранного профиля будет выходить через DE. После проверки каскада можно добавить [разделение российских и зарубежных сайтов](split-tunneling.md): российское выпускать с RU, остальное через DE. В отдельном гайде также объяснено, как сделать обход VPS на стороне Happ.

## 1. Купи два VPS и домен

**VPS** — арендованный сервер со своей операционной системой и публичным IP. В панели провайдера закажи два VPS:

| Параметр | Первый VPS, далее RU | Второй VPS, далее DE |
|---|---|---|
| Страна | Россия | Германия |
| Система | Ubuntu 24.04 LTS | Ubuntu 24.04 LTS |
| Архитектура | x86_64 / amd64 | x86_64 / amd64 |
| Для небольшой личной установки | От 1 vCPU и 1 ГБ RAM | От 1 vCPU и 1 ГБ RAM |
| Сеть | Публичный IPv4 | Публичный IPv4 |
| Доступ | SSH и веб-консоль провайдера | SSH и веб-консоль провайдера |

Проверь лимит трафика и скорость тарифа. Каскад использует трафик обоих VPS. Условия провайдера должны разрешать выбранное использование.

У регистратора купи домен и найди его раздел **DNS-записи**. Например, если куплен `my-vpn-domain.net`, ты сможешь создать `ru.my-vpn-domain.net` и `chat.my-vpn-domain.net`. Отдельно покупать эти поддомены не требуется.

Сохрани IP каждого VPS, SSH-порт, имя пользователя и первоначальный пароль или SSH-ключ в менеджере паролей. В этом гайде предполагается вход `root` на порту `22`. Если провайдер выдал другой порт, замени его в командах и правилах firewall. Если пользователь другой, войди под ним и выполни `sudo -i` для прав root.

### Все значения ниже демонстрационные

| В примерах | Замени на своё |
|---|---|
| `203.0.113.10` | Публичный IPv4 российского VPS |
| `198.51.100.20` | Публичный IPv4 немецкого VPS |
| `ru.example.net` | Поддомен `ru` купленного домена |
| `chat.example.net` | Поддомен `chat` купленного домена |
| `you@example.net` | Работающую почту для сертификатов |

Эти IP и домены предназначены для примеров. Перед выполнением каждой команды подставляй свои значения.

## 2. Подключись к серверам по SSH

**На компьютере** открой PowerShell через Пуск → Терминал в Windows. На macOS открой приложение Терминал, на Linux — терминал рабочего стола.

SSH позволяет выполнять команды на VPS. Подключись к DE, подставив его IP:

```powershell
ssh -p 22 root@198.51.100.20
```

При первом входе появится fingerprint — отпечаток ключа сервера. Сравни его с данными в панели или веб-консоли провайдера. После проверки введи `yes`, затем пароль. Символы пароля при вводе обычно не отображаются, это нормально.

Приглашение изменится примерно на `root@server:~#`. Теперь команды выполняются на DE. Проверь:

```bash
hostname
cat /etc/os-release
uname -m
```

Ожидаются Ubuntu 24.04 и `x86_64`. В другой вкладке локального терминала подключись к RU:

```powershell
ssh -p 22 root@203.0.113.10
```

Далее **на DE** означает окно SSH немецкого VPS, **на RU** — окно российского, **на компьютере** — локальный терминал. Выйти из SSH можно командой `exit`.

## 3. Создай DNS-записи

Открой раздел DNS своего домена у регистратора или DNS-провайдера. Добавь две записи:

| Тип | Имя / Host | Значение / Content | TTL |
|---|---|---|---|
| A | `ru` | IPv4 RU | Auto или 300 |
| A | `chat` | IPv4 DE | Auto или 300 |

Если форма требует полное имя, введи `ru.example.net` и `chat.example.net`, заменив `example.net` своим доменом. Если требует только имя внутри зоны, достаточно `ru` и `chat`.

В Cloudflare поставь этим записям **DNS only**, серое облако. Они должны указывать непосредственно на VPS. Если рабочий IPv6 на VPS не настроен, убери AAAA-записи этих поддоменов.

Проверь **на компьютере**. В Windows:

```powershell
Resolve-DnsName ru.example.net -Type A
Resolve-DnsName chat.example.net -Type A
```

В macOS / Linux:

```bash
dig +short A ru.example.net
dig +short A chat.example.net
```

Первая команда должна вернуть IPv4 RU, вторая — IPv4 DE. Если ещё видны старые значения, дождись обновления DNS. К сертификатам переходи после правильного результата.

## 4. Подготовь систему и открой порты

**На обоих VPS**, по очереди:

```bash
apt-get update
apt-get install -y curl ca-certificates openssl python3 ufw nano
timedatectl set-ntp true
timedatectl status
```

Проверь, что часы синхронизируются. **Порт** — номер сетевого входа в приложение на сервере. Для сайта, VPN и панели здесь используются отдельные порты.

| Где | Входящий порт | Назначение |
|---|---|---|
| Оба | 22/TCP или фактический SSH-порт | Вход администратора |
| Оба | 80/TCP | Выпуск и продление сертификатов |
| DE | 443/TCP | Собственный HTTPS для self SNI |
| DE | 58443/TCP | VPN-вход для RU |
| RU | 56080/TCP | VPN-вход для телефона |
| Оба | 58446/TCP | HTTPS-подписка, шаг 11 |

Если у провайдера включён внешний firewall, открой эти порты также там. Раздел может называться Firewall, Security Group или Сетевые правила.

**На DE**, если SSH использует порт 22:

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 58443/tcp
ufw allow 58446/tcp
ufw enable
ufw status
```

**На RU**, если SSH использует порт 22:

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 56080/tcp
ufw allow 58446/tcp
ufw enable
ufw status
```

Разреши фактический SSH-порт **до** `ufw enable`. После включения открой ещё одно SSH-подключение и проверь вход. Панели дальше привяжем к `127.0.0.1`, а доступ к ним организуем через SSH-туннели.

## 5. Подними HTTPS и разберись с self SNI

**SNI** — имя, передаваемое клиентом при начале TLS-соединения. **Reality** — защита соединения Xray с использованием HTTPS-цели. **Self SNI** здесь означает собственный домен, за которым работает управляемый тобой HTTPS-сайт.

| Поле | Что оно означает | Пример для телефона → RU |
|---|---|---|
| Address | Куда устанавливается соединение | `ru.example.net:56080` |
| SNI / Server Name | Имя внутри TLS ClientHello | `chat.example.net` |
| Target, настройка сервера | Обычный HTTPS-сервис для Reality | `chat.example.net:443` |

На DE поднимем HTTPS с помощью **Caddy**. Он получит публичный сертификат и будет его продлевать. [Reality](https://xtls.github.io/en/config/transports/reality.html), [автоматический HTTPS Caddy](https://caddyserver.com/docs/automatic-https)

Следующие действия рассчитаны на чистый DE VPS со свободными `80/443`. **На DE**:

```bash
apt-get install -y caddy
nano /etc/caddy/Caddyfile
```

В редакторе замени содержимое файла следующим, подставив свои почту и домен:

```caddyfile
{
    email you@example.net
    acme_ca https://acme-v02.api.letsencrypt.org/directory
}

chat.example.net {
    respond "OK" 200
}
```

Для сохранения нажми **Ctrl+O**, затем **Enter**. Для выхода — **Ctrl+X**. Запусти:

```bash
caddy validate --config /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl restart caddy
systemctl is-active caddy
```

Ожидается `active`. Дождись сертификата и открой **на компьютере** `https://chat.example.net/`. Должен появиться текст `OK` с действительным HTTPS-сертификатом. Если этого нет, проверь DNS, порты и журнал `journalctl -u caddy -n 60 --no-pager` на DE.

Проверь HTTPS-цель **с RU**:

```bash
curl --fail https://chat.example.net/
openssl s_client -connect chat.example.net:443 \
  -servername chat.example.net -verify_hostname chat.example.net \
  -verify_return_error -tls1_3 -alpn h2 </dev/null
```

Нужны `OK`, `Verify return code: 0 (ok)` и `ALPN protocol: h2`. Target дальше будет указывать на этот сайт на `443`. Направление Target обратно в VPN-вход создаст цикл.

## 6. Установи 3x-ui и открой панели

**3x-ui** — веб-панель управления. **Xray** — дочерний процесс, который обслуживает VPN-подключения. В этом гайде используем одну закреплённую версию панели `v3.11.0` на обоих серверах. [Установка 3x-ui](https://github.com/MHSanaei/3x-ui/tree/v3.11.0#quick-start)

Выполни **на DE, затем на RU**:

```bash
curl --fail --location \
  https://raw.githubusercontent.com/MHSanaei/3x-ui/v3.11.0/install.sh \
  --output /root/install-3x-ui.sh
bash /root/install-3x-ui.sh v3.11.0
```

В вопросах установщика выбери **SQLite**. Для TLS панели выбери **4, без SSL/TLS**, затем согласись на привязку к **127.0.0.1**. Панель будет доступна через защищённый SSH-туннель. Сохрани выданные логин и пароль панели. Они отдельные от SSH-пароля VPS.

После установки зададим известные порты и путь. **На DE**:

```bash
/usr/local/x-ui/x-ui setting -listenIP 127.0.0.1 -port 58292 -webBasePath /panel/
systemctl restart x-ui
systemctl is-active x-ui
```

**На RU**:

```bash
/usr/local/x-ui/x-ui setting -listenIP 127.0.0.1 -port 58291 -webBasePath /panel/
systemctl restart x-ui
systemctl is-active x-ui
```

На каждом сервере выполни `ss -ltn`. Для панели ожидается `127.0.0.1` и соответствующий порт.

Открой **на компьютере** ещё две вкладки терминала. В первой запусти туннель DE:

```powershell
ssh -p 22 -N -L 58292:127.0.0.1:58292 root@198.51.100.20
```

Во второй — туннель RU:

```powershell
ssh -p 22 -N -L 58291:127.0.0.1:58291 root@203.0.113.10
```

После ввода пароля окна могут выглядеть пустыми. Они удерживают туннели, оставь их открытыми. В браузере компьютера открой:

- Панель DE — `http://127.0.0.1:58292/panel/`.
- Панель RU — `http://127.0.0.1:58291/panel/`.

Войди в каждую с её логином и паролем. Далее названия разделов приведены также на английском для другого языка интерфейса.

## 7. Создай вход DE

**Inbound / Входящее подключение** задаёт, как сервер принимает клиента. Для входа DE клиентом станет RU.

В панели **DE → Inbounds / Входящие подключения → Add inbound / Добавить** заполни:

| Поле | Значение |
|---|---|
| Remark / Название | `de-relay` |
| Enable | Включено |
| Protocol | `vless` |
| Listen IP | Пусто, все интерфейсы |
| Port | `58443` |
| Transport / Transmission | `xhttp` |
| XHTTP Path | `/xhttp` |
| XHTTP Mode | `auto` |
| Security | `Reality` |
| Target / Dest | `chat.example.net:443` |
| Server Names / SNI | `chat.example.net` |
| Fingerprint, если есть | `chrome` |

У Reality-ключей нажми **Generate / Get New Keys**. Для Short ID также используй генерацию. Это параметры конкретного входа DE.

В секции клиента создай запись:

- Название / Email — `ru-relay`.
- UUID / ID — сгенерируй кнопкой панели.
- Enable — включено.
- Flow — пусто / `none`.
- Срок действия и лимит трафика для первой проверки — без ограничения.

Сохрани вход. **UUID** определяет клиента VLESS. **Private Key** — закрытый ключ Reality на сервере. **Public Key** — соответствующий публичный ключ для клиента. **Short ID** — дополнительный параметр проверки Reality.

В действиях клиента `ru-relay` нажми **Share / QR / Copy link**. Сохрани VLESS-ссылку в менеджере паролей. Она понадобится для соединения RU с DE. Доступ к ссылке позволяет использовать этот DE-вход.

Открой на DE **Xray Settings / Настройки Xray → Outbounds / Исходящие подключения**. Проверь наличие `direct` с протоколом `freedom` — это прямой выход VPS в интернет. Если его нет, создай. Первым обычным outbound для этого гайда должен быть `direct`.

**На DE** примени и проверь:

```bash
systemctl restart x-ui
systemctl is-active x-ui
ss -ltn 'sport = :58443'
```

Ожидаются `active` и слушающий `58443`.

## 8. Создай вход RU

В панели **RU → Inbounds → Add inbound** создай профиль телефона:

| Поле | Значение |
|---|---|
| Remark / Название | `RU-DE cascade` |
| Enable | Включено |
| Protocol | `vless` |
| Listen IP | Пусто, все интерфейсы |
| Port | `56080` |
| Transport / Transmission | `xhttp` |
| XHTTP Path | `/xhttp` |
| XHTTP Mode | `auto` |
| Security | `Reality` |
| Target / Dest | `chat.example.net:443` |
| Server Names / SNI | `chat.example.net` |
| Share Address / Адрес для ссылки | `ru.example.net` |

Для RU сгенерируй **новую пару** Reality-ключей и Short ID. В секции клиента создай `phone`, сгенерируй ему UUID, включи его и оставь Flow пустым. Для первой проверки убери ограничения времени и трафика. Сохрани.

Ключи RU относятся к соединению телефона с RU. Ключи DE относятся к соединению RU с DE. В следующем шаге RU будет клиентом DE и получит параметры DE.

**На RU**:

```bash
systemctl restart x-ui
systemctl is-active x-ui
ss -ltn 'sport = :56080'
```

Для маршрутизации понадобится **tag** — внутреннее имя созданного входа Xray. Выведи его **на RU**:

```bash
python3 - <<'PY'
import json
with open('/usr/local/x-ui/bin/config.json') as source:
    config = json.load(source)
print(next(item['tag'] for item in config['inbounds'] if item.get('port') == 56080))
PY
```

Скопируй результат, например `in-56080-xhttp`. Дальше используй фактическое значение команды.

## 9. Соедини RU с DE

**Outbound / Исходящее подключение** — способ отправки трафика дальше. **Routing rule / Правило маршрутизации** связывает нужный inbound с outbound.

### Добавь outbound на RU

В **RU-панели → Xray Settings → Outbounds → Add** открой вкладку **JSON**. В строку импорта вставь VLESS-ссылку клиента `ru-relay` из шага 7 и нажми **Import**. Задай тег `to-de-xhttp`.

Проверь импортированные параметры:

| Поле | Значение |
|---|---|
| Tag | `to-de-xhttp` |
| Protocol | `vless` |
| Address | `chat.example.net` или IPv4 DE |
| Port | `58443` |
| UUID / ID | UUID клиента `ru-relay` из DE |
| Encryption | `none` |
| Flow | Пусто |
| Network / Transport | `xhttp` |
| Path / Mode | `/xhttp` / `auto` |
| Security | `reality` |
| SNI / Server Name | `chat.example.net` |
| Public Key | Публичный Reality-ключ входа DE |
| Short ID | Short ID входа DE |
| Fingerprint | `chrome` |

Сохрани outbound. Импорт ссылки через JSON-вкладку предусмотрен в выбранной версии панели. [Редактор outbound в 3x-ui](https://github.com/MHSanaei/3x-ui/blob/v3.11.0/frontend/src/pages/xray/outbounds/OutboundFormModal.tsx)

### Создай правило на RU

В **RU-панели → Xray Settings → Routing Rules / Маршрутизация → Add**:

1. Выбери тип `field`, если интерфейс показывает это поле.
2. В **Inbound Tags** укажи тег входа `56080`, полученный в шаге 8.
3. В **Outbound Tag** выбери `to-de-xhttp`.
4. Поля доменов, IP, портов, протоколов и пользователей оставь пустыми. Правило охватит весь трафик этого входа.
5. Сохрани правило выше общих правил, которые могли бы перехватить этот трафик. Служебное правило API панели должно остаться первым.

Так выглядит один объект такого правила. Если сверяешь JSON, подставь свой тег:

```json
{
  "type": "field",
  "inboundTag": ["TAG_ИЗ_ШАГА_8"],
  "outboundTag": "to-de-xhttp"
}
```

В интерфейсе достаточно заполнить перечисленные поля. [Редактор правил 3x-ui](https://github.com/MHSanaei/3x-ui/blob/v3.11.0/frontend/src/pages/xray/routing/RuleFormModal.tsx)

**На RU** примени:

```bash
systemctl restart x-ui
systemctl is-active x-ui
pgrep -P "$(systemctl show -p MainPID --value x-ui)" -f xray-linux-amd64
```

Ожидаются `active` и PID Xray. После изменения настроек перезапускай 3x-ui на затронутом VPS и проверяй также дочерний Xray.

## 10. Подключи телефон через Happ

Установи Happ из магазина своего телефона по ссылке с официального сайта приложения. В **RU-панели** открой клиента `phone` входа `RU-DE cascade` и покажи QR-код либо скопируй его VLESS-ссылку на телефон.

В Happ нажми **+ → Scan QR / Сканировать QR** или **+ → Import from clipboard / Из буфера**. Выбери добавленный профиль. Если параметры доступны для просмотра, проверь `ru.example.net`, порт `56080`, XHTTP, `/xhttp`, Reality и SNI `chat.example.net`. [Добавление профиля в Happ](https://www.happ.su/main/faq/adding-configuration-subscription)

Для первоначальной проверки используй весь трафик через VPN. Если в Happ уже есть пользовательские правила разделения трафика, отключи их применение на время этой проверки.

Включи профиль и подтверди создание VPN-конфигурации в системном диалоге телефона.

1. Открой `https://1.1.1.1/cdn-cgi/trace`. Ожидается текст. Строка `ip=` должна содержать публичный IPv4 DE.
2. Открой `https://example.com/`. Ожидается страница Example Domain.
3. Проверь несколько привычных сайтов и приложений.

Если `ip=` показывает RU, проверь правило маршрутизации и его порядок. Если запрос по IP работает, а домены зависают, проверь DNS. Если всё зависает, сверяй доступность портов и параметры Reality / XHTTP по разделу 12.

## 11. Добавь HTTPS-подписку

**Подписка** — URL, по которому Happ получает актуальные профили. Она позволяет обновить параметры после серверных изменений.

### Выпусти сертификат RU

DNS `ru.example.net` должен указывать на RU, а порт `80/TCP` — быть свободным и доступным извне. **На RU**, со своими доменом и почтой:

```bash
apt-get install -y certbot
certbot certonly --standalone --non-interactive --agree-tos \
  --email you@example.net -d ru.example.net
```

При успехе сертификат появится в `/etc/letsencrypt/live/ru.example.net/fullchain.pem`, ключ — в `privkey.pem` этого каталога. [Certbot standalone](https://eff-certbot.readthedocs.io/en/stable/using.html#standalone)

В **RU-панели → Settings / Настройки → Subscription / Подписка** включи сервер подписок:

| Поле | Значение |
|---|---|
| Port | `58446` |
| Listen IP | Пусто, все интерфейсы |
| Domain / Share domain | `ru.example.net` |
| Certificate file | `/etc/letsencrypt/live/ru.example.net/fullchain.pem` |
| Key file | `/etc/letsencrypt/live/ru.example.net/privkey.pem` |

Сохрани настройки. Если есть отдельный внешний URL подписки, используй `https://ru.example.net:58446` и путь из настроек панели. У клиента `phone` должен быть включён / сгенерирован **Subscription ID**. Скопируй полный URL из действий этого клиента. Так в нём будут правильные путь и идентификатор.

Настрой автоматическое продление **на RU**:

```bash
install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
cat > /etc/letsencrypt/renewal-hooks/deploy/restart-x-ui <<'SH'
#!/bin/sh
systemctl try-restart x-ui.service
SH
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/restart-x-ui
systemctl enable --now certbot.timer
certbot renew --dry-run
systemctl restart x-ui
```

Проверь **на Windows-компьютере**:

```powershell
curl.exe -I https://ru.example.net:58446/
```

На macOS / Linux используй `curl` вместо `curl.exe`. `404` на корневом пути допустим. По полному URL клиента должен приходить успешный ответ с профилем. Проверка сертификата должна проходить обычным HTTPS-запросом. При ошибке проверь домен и пути TLS-файлов.

Добавь полный URL в Happ через **+ → Из буфера**, обнови подписку и выбери `RU-DE cascade`. Ссылка подписки даёт доступ к конфигурациям, поэтому храни её как пароль. После серверных изменений обновляй подписку на телефоне.

### Отдельная подписка DE, по желанию

RU-подписки достаточно для каскада. Отдельная DE-подписка удобна для проверки прямого подключения к DE. Сертификат DE уже выдан Caddy. Для системной установки с указанным в шаге 5 центром ACME стандартные пути такие:

```text
/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory/chat.example.net/chat.example.net.crt
/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory/chat.example.net/chat.example.net.key
```

Проверь их **на DE**, заменив домен:

```bash
find /var/lib/caddy -type f -name 'chat.example.net.*'
```

В настройках подписки DE укажи `chat.example.net`, `58446` и найденные пути сертификата и ключа. После сохранения перезапусти 3x-ui.

Для перезапуска при обновлении сертификата создай watcher **на DE**, подставив путь каталога своего домена:

```bash
cat > /etc/systemd/system/vpn-guide-cert.service <<'UNIT'
[Unit]
Description=Restart 3x-ui after Caddy certificate renewal
[Service]
Type=oneshot
ExecStart=/bin/systemctl try-restart x-ui.service
UNIT

cat > /etc/systemd/system/vpn-guide-cert.path <<'UNIT'
[Unit]
Description=Watch Caddy certificate for VPN subscription
[Path]
PathChanged=/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory/chat.example.net
Unit=vpn-guide-cert.service
[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now vpn-guide-cert.path
systemctl restart x-ui
```

## 12. Обслуживание и диагностика

### После первоначальной настройки

Happ работает с выбранным профилем. Окна SSH и браузер с панелями можно закрыть. При следующем входе в панель снова открой соответствующий SSH-туннель.

Для нового человека создай отдельного клиента на RU-входе и выдай его ссылку. DE-клиент `ru-relay` обслуживает соединение между VPS, его статистика будет общей для прошедшего через него трафика RU.

Перед обновлением экспортируй базу каждой панели через её раздел Backup / Database и сохрани версии панели и Xray. База содержит секреты клиентов. Для восстановления расширенной конфигурации из снимков в репозитории есть отдельный [комплект восстановления](../README.md#восстановление-из-снимков). Его проверки рассчитаны на порты из описания инфраструктуры.

### Если соединение перестало работать

Запиши время и часовой пояс телефона. На VPS текущее время показывает `date -Is`. Сверяй журнал с учётом разницы часовых поясов.

На нужном сервере выполни:

```bash
systemctl is-active x-ui
journalctl -u x-ui --since '10 minutes ago' --no-pager
ss -ltn
```

Если Xray пишет в файл, его путь можно узнать этой командой. Она выводит только настройки журналов:

```bash
python3 - <<'PY'
import json
with open('/usr/local/x-ui/bin/config.json') as source:
    print(json.load(source).get('log', {}))
PY
```

| Симптом | Что проверить |
|---|---|
| SSH недоступен | IP, SSH-порт и firewall провайдера. Зайди в веб-консоль VPS. |
| Панель не открывается | Локальный SSH-туннель, его порт, путь `/panel/`, служба `x-ui`. |
| Сертификат не выпускается | DNS A/AAAA, доступность 80/443 и журнал Caddy / Certbot. |
| Happ не запускает Xray | Поле, указанное в ошибке. Для GeoSite проверь наличие категории в загруженном файле. |
| Порт доступен, но сайты зависают | UUID, Public Key, Short ID, SNI и одинаковые XHTTP Path / Mode. |
| `stream-one mode is not allowed` | На входе стоит ограничивающий режим. По этому гайду используется `auto`. |
| Внешний IP российский | Тег входа в правиле RU, outbound `to-de-xhttp` и порядок правил. |
| IP открывается, домены зависают | DNS в Happ. Для проверки можно использовать доступный DoH `https://cloudflare-dns.com/dns-query` с IP `1.1.1.1`. |
| После правки ничего не изменилось | Перезапуск 3x-ui / Xray, обновление подписки и переподключение профиля Happ. |

Для проверки самого выхода DE выполни **на DE** `curl -I https://example.com/`, затем проверь сайт с телефона через каскад. По результатам можно отделить проблему выхода DE от проблемы пути до него.

Свой домен даёт управление DNS и HTTPS-целью. Доступность подключения зависит также от сети пользователя. Проверь каскад и на Wi-Fi, и на мобильной сети, которыми планируешь пользоваться.
