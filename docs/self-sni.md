# Свой домен и self SNI для XHTTP + Reality

В этой схеме **self SNI** означает, что имя в Reality принадлежит тебе и за ним работает твой HTTPS-сайт. Happ подключается к одному адресу, а в TLS ClientHello отправляет другое имя. Сейчас клиент подключается к `ru.lxstvanteezy.ru:56080`, SNI указывает на `chat.lxstvanteezy.ru`, и обычный HTTPS для этого имени обслуживает Caddy на DE.

## 1. Настрой DNS своего домена

Нужен домен, у которого ты можешь менять DNS. Вместо `example.net` подставь свой.

| Запись | Тип | Значение |
|---|---|---|
| `ru.example.net` | A | Публичный IPv4 российского VPS |
| `chat.example.net` | A | Публичный IPv4 немецкого VPS |

Если DNS обслуживает Cloudflare, поставь эти записи в **DNS only**. Happ и 3x-ui должны подключаться прямо к соответствующим VPS на портах из [схемы](operations.md). AAAA добавляй только для рабочего IPv6 на соответствующем VPS.

```powershell
Resolve-DnsName ru.example.net -Type A
Resolve-DnsName chat.example.net -Type A
```

## 2. Подними HTTPS на немецком VPS

Разреши входящие TCP `80` и `443` на DE. Если Caddy уже установлен, добавь этот блок в его конфигурацию. После проверки Caddyfile перезагрузи конфигурацию. Caddy выпустит и будет продлевать публичный сертификат. [Документация Caddy](https://caddyserver.com/docs/automatic-https)

```caddyfile
chat.example.net {
    respond "OK" 200
}
```

Открой `https://chat.example.net/` из внешней сети. Для проверки TLS с RU можно использовать:

```bash
openssl s_client -connect chat.example.net:443 \
  -servername chat.example.net -verify_hostname chat.example.net \
  -verify_return_error -tls1_3 -alpn h2 </dev/null
```

Нужны успешная проверка сертификата и ALPN `h2`. Используй полноценный сайт или простую страницу Caddy. В поле Target укажи этот HTTPS-сервис на `443`. Направление Target обратно в Reality-вход создаст цикл. [Документация Xray REALITY](https://xtls.github.io/en/config/transports/reality.html)

## 3. Настрой 3x-ui и Happ

В таблице приведён пример настройки второго RU-входа и DE-реле. Для каждой пары «вход и его клиент» сгенерируй отдельные UUID клиента, Reality key pair и Short ID средствами панели. Закрытый Reality-ключ остаётся на принимающем VPS. Клиент использует соответствующий публичный ключ и Short ID.

| Поле | Клиент Happ → RU | Исходящий RU → DE |
|---|---|---|
| Address | `ru.example.net` | Публичный IPv4 DE или `chat.example.net` |
| Port | `56080` | `58443` |
| Protocol / security | VLESS / Reality | VLESS / Reality |
| Transport / Path / Mode | XHTTP / `/xhttp` / `auto` | XHTTP / `/xhttp` / `auto` |
| SNI / serverName | `chat.example.net` | `chat.example.net` |
| Target на принимающем VPS | `chat.example.net:443` | `chat.example.net:443` |
| Flow | Пусто | Пусто |

На обоих Reality-входах добавь `chat.example.net` в Server Names. У RU-входа задай Share Address `ru.example.net`, чтобы подписка указывала на правильный VPS. На RU создай правило от тега второго входа к outbound `to-de-xhttp`. В outbound вставь клиентские параметры, выданные DE-входом. На DE трафик реле должен идти в `direct`.

Имя в URL подписки должно совпасть с сертификатом самого слушателя подписок. Для RU это `https://ru.example.net:58446/…`, для DE — `https://chat.example.net:58446/…`. Для RU выпусти сертификат отдельно, например Certbot с HTTP-01 на `80/TCP`. В настройках подписок укажи полный сертификат и его ключ.

После правок перезапусти 3x-ui на затронутых VPS и проверь перезапуск Xray. Обнови подписку Happ, выбери второй RU-вход и проверь выход через DE. [Команды проверки](operations.md#применение-и-проверка)

## Перенос на другой домен

Обнови DNS и HTTPS на новом домене, затем замени имена в подписках, Share Address и Reality Target / Server Names. Измени SNI также в RU outbound к DE. Клиентам потребуется URL подписки на новом домене. Если действующие профили должны пережить перенос, сохрани UUID и соответствующие Reality-ключи, сделай новый комплект резервных копий и только после проверки выводи старые имена из эксплуатации.
