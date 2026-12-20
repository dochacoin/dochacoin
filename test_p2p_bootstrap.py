# SPDX-License-Identifier: GPL-3.0-or-later
import gc
import tempfile
import unittest
import warnings
from contextlib import AsyncExitStack

import trio
from libp2p.discovery.rendezvous import RendezvousClient
from libp2p.peer.peerinfo import PeerInfo
from multiaddr import Multiaddr

import bootstrap


class TestBootstrap(unittest.TestCase):
    def test_lan_ip_is_not_loopback(self):
        ip = bootstrap.lan_ip()
        self.assertFalse(ip.startswith("127."))

    def test_host_gets_stable_addr_format(self):
        async def go():
            host = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            try:
                async with host.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                    addr = bootstrap.format_addr(host, 0)
                    self.assertTrue(addr.startswith("/ip4/"))
                    self.assertIn("/p2p/", addr)
                    self.assertEqual(addr, bootstrap.format_addr(host, 0))
            finally:
                await host.close()

        trio.run(go)

    def test_rendezvous_shutdown_closes_tcp_socket(self):
        # Force finalizers here so a leaked socket cannot surface in a later test.
        gc.collect()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            trio.run(self._register_and_discover)
            gc.collect()
        leaks = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)
                 and "unclosed <socket.socket" in str(w.message)]
        self.assertEqual(leaks, [])

    def test_client_registers_and_discovers(self):
        trio.run(self._register_and_discover)

    async def _register_and_discover(self):
        listen = Multiaddr("/ip4/127.0.0.1/tcp/0")
        async with AsyncExitStack() as stack:
            srv = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            stack.push_async_callback(srv.close)
            await stack.enter_async_context(srv.run([listen]))
            bootstrap.serve_rendezvous(srv)

            cli = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            stack.push_async_callback(cli.close)
            await stack.enter_async_context(cli.run([listen]))
            await cli.connect(PeerInfo(srv.get_id(), [srv.get_addrs()[0]]))
            # Disconnect while the client's swarm is still running. Once cli.run()
            # exits its background tasks can no longer finish the TCP shutdown.
            stack.push_async_callback(cli.disconnect, srv.get_id())
            rc = RendezvousClient(cli, srv.get_id())
            stack.push_async_callback(rc.close)
            await rc.register(bootstrap.NAMESPACE)
            peers, _ = await rc.discover(bootstrap.NAMESPACE)
            self.assertEqual([p.peer_id for p in peers], [cli.get_id()])


if __name__ == "__main__":
    unittest.main()
