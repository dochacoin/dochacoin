# SPDX-License-Identifier: GPL-3.0-or-later

# Контрактный кошелёк AA v0.1

**До активации не пополняйте кошелёк.** В chain.py константа
`AA_ACTIVATION_HEIGHT = None` отключает новые системные вызовы.
Для новой изолированной сети можно задать высоту 1 на всех узлах до запуска.
Для действующей сети нужна согласованная будущая высота. Симуляция RPC
использует высоту следующего блока. Запустить тесты без изменения настроек
можно из корня проекта.

```sh
python -m unittest test_aa_block test_native_balances c_sdk.test_smart_account
```

## CLI и TUI

В TUI нажмите **A** или откройте вкладку **Smart Account**. Сверху видны
статус сети и публичный ключ локального кошелька. Введите сохранённый адрес
и нажмите «Обновить список и состояние». Для нового кошелька нажмите
«Создать Smart Account» и дождитесь подтверждения деплоя перед пополнением.
Компиляция требует RISC-V GCC. В TUI используется локальный узел без RPC.

Для CLI запустите узел с RPC и существующим каталогом данных. Пример
для PowerShell предполагает, что в сети уже добываются блоки.

```powershell
python main.py --headless --rpc --data-dir .\data
```

Во втором терминале используйте тот же каталог с wallet.pem. Подписание
происходит локально. Для другого доверенного узла укажите параметр
`--rpc http://127.0.0.1:8545` перед именем подкоманды.

```powershell
$env:DOCHACOIN_DB_PATH = (Resolve-Path .\data).Path
python main.py wallet account public-key
$account = python main.py wallet account create
python main.py wallet account list
python main.py wallet account info $account
# После deployed=true и active=true
python main.py wallet account fund $account 1000
# После подтверждения пополнения замените адрес получателя
$recipient = 'HEX_АДРЕС_ПОЛУЧАТЕЛЯ'
python main.py wallet account send $account $recipient 100 --gas 500000
```

Команда create выводит адрес, остальные отправки возвращают хеш транзакции.
Проверяйте подтверждение и nonce перед следующим действием. Обычный кошелёк
оплачивает весь указанный газ. Если симуляция не проходит, вызов не отправляется.
Локальные записи лежат в smart_accounts рядом с wallet.pem. Сохраняйте резервные
копии ключей и записей. После ошибки отправки деплоя запись может остаться
в списке без подтверждённого контракта.

### Совместное подписание

1. Получите публичные ключи через `public-key`. Для перехода с одного владельца
   на двух выполните `python main.py wallet account rotate $account 2 $keyA $keyB`.
   Перед отправкой проверьте оба ключа. Дождитесь изменения порога в `info`.
2. Второй участник регистрирует кошелёк через `import $account $domain`.
   Сверьте адрес и домен из `info` с создателем по доверенному каналу.
   Импорт не подтверждает корректность переданного домена или логику контракта.
3. Подготовьте массив JSON, например `[{"to":"HEX_АДРЕС","amount":100}]`.
   Команда `prepare $account $json` вернёт тело операции. Для изменения состава
   используйте `prepare-rotation $account 2 $keyA $keyB`.
4. Каждый участник запускает `approve $account $body`, сверяет адрес и все
   действия, подтверждает и передаёт подпись отправителю.
5. Отправитель выполняет `submit $account $body $sigA $sigB --gas 1000000`.
   Все подкоманды выше идут после `python main.py wallet account`.
   В TUI этим шагам соответствуют поля подготовки, проверки и сбора подписей.
   Для порога 1 можно сразу отправить пакет через `batch $account $json`.

## Создание и перевод через Python SDK

Нужен RISC-V GCC из C SDK. В примере node — запущенный NodeController
с балансом для оплаты газа, owner — сохранённый identity.Wallet,
recipient — адрес получателя из 20 байт. Сохраните salt, account.address,
account.domain и сам байткод. Другая версия компилятора может изменить адрес.

```python
import secrets
from c_sdk.smart_account import batch, build_account, transfer

salt = secrets.token_bytes(32)
account, code = build_account(owner.public_key, salt)
address = account.address.hex()
deployed = node.deploy(code.hex())
assert deployed == address
# После подтверждения деплоя пополните кошелёк в нанодочах.
node.submit_transfer(address, 1000)
# Дождитесь подтверждения пополнения. Начальный nonce равен нулю.
body = batch(0, [transfer(recipient, 100)])
approval = account.approve(body, owner)
txid = node.call(address, account.encode(body, [approval]), gas=500_000)
```

Лимит газа в примере ориентировочный. Внешний отправитель подписывает обычную
транзакцию v4 и полностью оплачивает заявленный газ даже при откате.
Проверьте статус исполнения перед следующей операцией. Через
`dochacoin_call` передайте `0x00` для чтения nonce кошелька, `0x01` для
порога подписей или `0x02` для количества владельцев. Ответ — число big-endian.

## Смена владельцев и multisig

После первого успешного перевода текущий владелец может установить порог
2 из 3. Заранее проверьте доступность всех новых ключей. Восстановления нет.

```python
from c_sdk.smart_account import rotate

body = rotate(1, 2, [key_a, key_b, key_c])  # публичные ключи по 32 байта
payload = account.encode(body, [account.approve(body, owner)])
node.call(address, payload, gas=500_000)
```

После подтверждения следующую операцию с nonce 2 подписывают любые два
разных владельца. Каждый локально проверяет тело операции и вызывает
`account.approve(body, wallet)`. Отправитель собирает результат через
`account.encode(body, [approval_a, approval_b])`. Закрытые ключи ему не нужны.

## Ограничения

- До 10 владельцев и 8 действий в одном пакете. Для вызова контракта
  используйте `c_sdk.smart_account.call(target, gas, data)` с данными до 1024 байт.
- При ошибке действия откатывается весь пакет вместе с nonce кошелька.
  Внешний nonce расходуется. Подпись не имеет срока действия и может быть
  повторно предъявлена до изменения nonce кошелька.
- Начальный ключ и домен, вычисленный из salt и идентификатора сети, входят
  в байткод. Кошелёк проверяет сеть через `chain_id()`. Для разделения сетей
  нужны разные идентификаторы. Подпись охватывает домен, адрес и тело операции.
- C SDK предоставляет `balance(&address, &out)` и `transfer(&recipient, &amount)`.
  Суммы — uint256 little-endian. Контракт тратит только собственный баланс.
