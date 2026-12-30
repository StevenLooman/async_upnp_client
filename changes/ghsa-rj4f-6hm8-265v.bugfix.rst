**Limit the backlog of events for unknown subscriptions (GHSA-rj4f-6hm8-265v, CWE-770)**

``UpnpEventHandler`` kept every NOTIFY with an unknown ``SID`` in a backlog, in case it was the initial event of a subscription whose SUBSCRIBE response had not arrived yet. The backlog had no limit and was never cleared, so anyone who could reach the notify server could exhaust the memory of the process by sending NOTIFYs with distinct SIDs.

An event with an unknown ``SID`` is now only kept while a SUBSCRIBE, or the renewal of one, is pending. The backlog holds at most ``BACKLOG_MAX_ENTRIES`` (32) events with together at most ``BACKLOG_MAX_SIZE`` (about 4 million) characters of body, dropping the oldest first. It is cleared once no SUBSCRIBE is pending and by ``async_unsubscribe_all()``. Only the body is kept, so ``on_pre_notify`` is no longer called a second time when the event is replayed. An error raised by ``on_event`` for such an event is logged, and no longer makes ``async_subscribe()`` fail.

Any other NOTIFY with an unknown ``SID``, and any with an empty one, is answered with 412 Precondition Failed instead of 200 (UDA 1.1 section 4.3.2, table 4-7). Some devices cancel a subscription on this response, which is only given for subscriptions the event handler does not have.

``AiohttpNotifyServer`` now refuses a NOTIFY with a body larger than ``NOTIFY_MAX_BODY_SIZE`` (256 KiB) with 413, and one with more than ``NOTIFY_MAX_HEADERS`` (64) headers with 400. A NOTIFY whose body does not arrive within ``NOTIFY_BODY_TIMEOUT`` (30) seconds is answered with 408, and the connection is closed. Bodies are no longer decompressed, as older versions of aiohttp do so without a limit. A body which cannot be decoded is answered with 400, instead of 500.
