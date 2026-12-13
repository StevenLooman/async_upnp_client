**Do not follow HTTP redirects of UPnP devices (GHSA-hgjw-7pcx-wqrh, CWE-918)**

The URLs of a service are checked to be on the same host as the device description since 0.47.1 (GHSA-94v4-2fvf-ff8p), and discovered locations are checked not to be a loopback or IPv4 link-local address. HTTP redirects were followed without any check, so a rogue device could answer a request with a redirect and still have it sent to the loopback interface of the client or to another host.

Redirects are no longer followed when retrieving device and service descriptions, calling actions, pinging a device, and subscribing to, renewing and unsubscribing from events. A redirect is now handled like any other unexpected HTTP status: an ``UpnpResponseError`` is raised, or for ``DescriptionCache`` no description is returned. A ping does not look at the HTTP status, so it still succeeds. This also applies if an ``on_pre_*`` hook builds a new request. ``HttpRequest`` has a new field ``allow_redirects`` for this; implementations of ``UpnpRequester`` outside this library have to honour it.

Devices which redirect these requests, also to a URL on the same host, no longer work. Redirects of the URL of media to play, as given to ``DmrDevice.construct_play_media_metadata``, are still followed.
