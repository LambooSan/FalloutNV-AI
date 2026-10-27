#include "Bridge.h"

#include <WinSock2.h>
#include <WS2tcpip.h>

namespace fnvai
{
	namespace
	{
		constexpr int kReconnectDelayMs = 2000;
		constexpr int kPollIntervalMs = 50;

		bool SendAll(SOCKET socket, const std::string& data)
		{
			size_t sent = 0;
			while (sent < data.size())
			{
				const int n = send(socket, data.data() + sent, static_cast<int>(data.size() - sent), 0);
				if (n == SOCKET_ERROR)
					return false;
				sent += n;
			}
			return true;
		}

		SOCKET Connect(const std::string& host, std::uint16_t port)
		{
			addrinfo hints{};
			hints.ai_family = AF_INET;
			hints.ai_socktype = SOCK_STREAM;
			hints.ai_protocol = IPPROTO_TCP;

			addrinfo* result = nullptr;
			if (getaddrinfo(host.c_str(), std::to_string(port).c_str(), &hints, &result) != 0)
				return INVALID_SOCKET;

			SOCKET s = socket(result->ai_family, result->ai_socktype, result->ai_protocol);
			if (s != INVALID_SOCKET && connect(s, result->ai_addr, static_cast<int>(result->ai_addrlen)) == SOCKET_ERROR)
			{
				closesocket(s);
				s = INVALID_SOCKET;
			}
			freeaddrinfo(result);

			if (s != INVALID_SOCKET)
			{
				// Messages are small and latency matters more than throughput.
				BOOL noDelay = TRUE;
				setsockopt(s, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&noDelay), sizeof(noDelay));
			}
			return s;
		}
	}

	void Bridge::Start(std::string host, std::uint16_t port)
	{
		if (m_thread.joinable())
			return;
		m_host = std::move(host);
		m_port = port;
		m_stop = false;
		m_thread = std::thread(&Bridge::Run, this);
	}

	void Bridge::Stop()
	{
		if (!m_thread.joinable())
			return;
		m_stop = true;
		m_wake.notify_all();
		m_thread.join();
	}

	void Bridge::SetHello(json hello)
	{
		std::lock_guard lock(m_mutex);
		m_hello = std::move(hello);
	}

	bool Bridge::Send(json message)
	{
		if (!m_connected)
			return false;
		std::lock_guard lock(m_mutex);
		m_outgoing.push_back(std::move(message));
		return true;
	}

	std::vector<json> Bridge::TakeIncoming()
	{
		std::lock_guard lock(m_mutex);
		return std::exchange(m_incoming, {});
	}

	void Bridge::Sleep(int milliseconds)
	{
		std::unique_lock lock(m_mutex);
		m_wake.wait_for(lock, std::chrono::milliseconds(milliseconds), [this] { return m_stop.load(); });
	}

	void Bridge::Run()
	{
		WSADATA wsa;
		WSAStartup(MAKEWORD(2, 2), &wsa);

		while (!m_stop)
		{
			const SOCKET s = Connect(m_host, m_port);
			if (s == INVALID_SOCKET)
			{
				Sleep(kReconnectDelayMs);
				continue;
			}

			{
				std::lock_guard lock(m_mutex);
				m_outgoing.clear();  // anything queued for the previous connection is stale
				if (!m_hello.is_null())
					m_outgoing.push_back(m_hello);
			}
			m_connected = true;

			std::string inbox;
			char buffer[4096];
			while (!m_stop)
			{
				std::deque<json> outgoing;
				{
					std::lock_guard lock(m_mutex);
					outgoing.swap(m_outgoing);
				}

				bool ok = true;
				for (const json& message : outgoing)
				{
					// Invalid UTF-8 is replaced rather than throwing on the network thread.
					ok = SendAll(s, message.dump(-1, ' ', false, json::error_handler_t::replace) + "\n");
					if (!ok)
						break;
				}
				if (!ok)
					break;

				fd_set readable;
				FD_ZERO(&readable);
				FD_SET(s, &readable);
				timeval timeout{0, kPollIntervalMs * 1000};
				const int ready = select(0, &readable, nullptr, nullptr, &timeout);
				if (ready == SOCKET_ERROR)
					break;
				if (ready == 0)
					continue;

				const int n = recv(s, buffer, sizeof(buffer), 0);
				if (n <= 0)
					break;
				inbox.append(buffer, n);

				size_t newline;
				while ((newline = inbox.find('\n')) != std::string::npos)
				{
					std::string line = inbox.substr(0, newline);
					inbox.erase(0, newline + 1);
					json message = json::parse(line, nullptr, false);
					if (message.is_discarded())
						continue;
					std::lock_guard lock(m_mutex);
					m_incoming.push_back(std::move(message));
				}
			}

			m_connected = false;
			closesocket(s);
			if (!m_stop)
				Sleep(kReconnectDelayMs);
		}

		WSACleanup();
	}
}
