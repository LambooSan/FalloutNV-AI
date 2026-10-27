#pragma once

#include <nlohmann/json.hpp>

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace fnvai
{
	using json = nlohmann::json;

	// Connection to the companion process over a localhost TCP socket.
	//
	// Wire format: newline-delimited JSON, one UTF-8 object per line.
	// All socket work happens on a background thread, so a slow or dead
	// companion can never stall the game. The game thread only touches the
	// queues through Send() / TakeIncoming().
	class Bridge
	{
	public:
		~Bridge() { Stop(); }

		void Start(std::string host, std::uint16_t port);
		void Stop();

		// Sent first on every (re)connect so the companion knows who we are.
		void SetHello(json hello);

		// Queues a message. Returns false (and drops it) when not connected,
		// so callers can tell the player that the companion is not running.
		bool Send(json message);

		// Returns and clears everything received since the last call.
		std::vector<json> TakeIncoming();

		bool IsConnected() const { return m_connected; }

	private:
		void Run();
		void Sleep(int milliseconds);

		std::string m_host;
		std::uint16_t m_port = 0;
		std::thread m_thread;
		std::atomic<bool> m_stop{false};
		std::atomic<bool> m_connected{false};

		std::mutex m_mutex;
		std::condition_variable m_wake;
		json m_hello;
		std::deque<json> m_outgoing;
		std::vector<json> m_incoming;
	};
}
