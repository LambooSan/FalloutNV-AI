#include "AutoStart.h"

#include <WinSock2.h>
#include <WS2tcpip.h>
#include <windows.h>

#include "PluginAPI.h"  // _MESSAGE

namespace fnvai::autostart
{
	namespace
	{
		HANDLE g_job = nullptr;  // kept open for the game's lifetime: closing it ends the companion

		std::wstring ReadString(const std::filesystem::path& ini, const wchar_t* key, const wchar_t* fallback)
		{
			wchar_t value[2048];
			GetPrivateProfileStringW(L"AutoStart", key, fallback, value, static_cast<DWORD>(std::size(value)),
				ini.c_str());
			return value;
		}

		std::string Narrow(const std::wstring& text)
		{
			const int size = WideCharToMultiByte(CP_UTF8, 0, text.c_str(), -1, nullptr, 0, nullptr, nullptr);
			std::string result(size > 0 ? size - 1 : 0, '\0');
			if (size > 1)
				WideCharToMultiByte(CP_UTF8, 0, text.c_str(), -1, result.data(), size, nullptr, nullptr);
			return result;
		}

		// The command line for the log: a relay's --token stays out of it.
		std::string Shown(std::wstring command)
		{
			const size_t at = command.find(L"--token");
			if (at != std::wstring::npos)
			{
				size_t start = command.find_first_not_of(L" =", at + 7);
				if (start != std::wstring::npos)
					command.replace(start, command.find(L' ', start) - start, L"***");
			}
			return Narrow(command);
		}

		bool IsThisComputer(const std::string& host)
		{
			return host == "127.0.0.1" || host == "localhost" || host == "::1";
		}

		// Something accepts connections on the port already: a companion or relay is running.
		bool Listening(std::uint16_t port)
		{
			WSADATA wsa;
			if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0)
				return false;
			bool listening = false;
			SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
			if (s != INVALID_SOCKET)
			{
				sockaddr_in address{};
				address.sin_family = AF_INET;
				address.sin_port = htons(port);
				inet_pton(AF_INET, "127.0.0.1", &address.sin_addr);
				// Windows retries a refused connection for a second or two, even on this computer: wait
				// a moment only, as a listening companion here answers well within it.
				u_long nonBlocking = 1;
				ioctlsocket(s, FIONBIO, &nonBlocking);
				if (connect(s, reinterpret_cast<sockaddr*>(&address), sizeof(address)) == 0)
					listening = true;
				else if (WSAGetLastError() == WSAEWOULDBLOCK)
				{
					fd_set writable, failed;
					FD_ZERO(&writable);
					FD_ZERO(&failed);
					FD_SET(s, &writable);
					FD_SET(s, &failed);
					timeval wait{0, 300 * 1000};
					listening = select(0, nullptr, &writable, &failed, &wait) > 0 && FD_ISSET(s, &writable);
				}
				closesocket(s);
			}
			WSACleanup();
			return listening;
		}

		HANDLE KillOnCloseJob()
		{
			HANDLE job = CreateJobObjectW(nullptr, nullptr);
			if (!job)
				return nullptr;
			JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
			limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
			if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)))
			{
				CloseHandle(job);
				return nullptr;
			}
			return job;
		}
	}

	Settings Read(const std::filesystem::path& ini)
	{
		Settings s;
		s.enabled = GetPrivateProfileIntW(L"AutoStart", L"Enabled", 0, ini.c_str()) != 0;
		s.dir = ReadString(ini, L"Dir", L"");
		s.args = ReadString(ini, L"Args", s.args.c_str());
		s.closeWithGame = GetPrivateProfileIntW(L"AutoStart", L"CloseWithGame", 1, ini.c_str()) != 0;
		s.window = static_cast<int>(GetPrivateProfileIntW(L"AutoStart", L"Window", 1, ini.c_str()));
		return s;
	}

	void Start(const Settings& settings, const std::string& host, std::uint16_t port)
	{
		if (!settings.enabled)
			return;
		if (!IsThisComputer(host))
		{
			_MESSAGE("autostart: the companion is expected at %s, not on this computer: not starting it "
				"(a friend runs `fnvai relay` here, with Host=127.0.0.1)", host.c_str());
			return;
		}
		if (Listening(port))
		{
			_MESSAGE("autostart: something already listens on port %u (a companion started by hand?): not "
				"starting another", port);
			return;
		}
		const std::filesystem::path dir = settings.dir;
		const std::filesystem::path python = dir / L".venv" / L"Scripts" / L"python.exe";
		std::error_code error;
		if (settings.dir.empty() || !std::filesystem::exists(python, error))
		{
			_ERROR("autostart: no %s ([AutoStart] Dir in FNVAI.ini must be the companion folder, with its "
				".venv set up)", Narrow(python.wstring()).c_str());
			return;
		}

		// -X utf8: the log keeps Cyrillic names even when written to a file.
		std::wstring command = L"\"" + python.wstring() + L"\" -X utf8 " + settings.args;
		STARTUPINFOW startup{};
		startup.cb = sizeof(startup);
		DWORD flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT;
		HANDLE log = INVALID_HANDLE_VALUE;
		if (settings.window <= 0)
		{
			SECURITY_ATTRIBUTES inherit{sizeof(inherit), nullptr, TRUE};
			log = CreateFileW((dir / L"fnvai.log").c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
				&inherit, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
			flags |= CREATE_NO_WINDOW;
			if (log != INVALID_HANDLE_VALUE)
			{
				startup.dwFlags |= STARTF_USESTDHANDLES;
				startup.hStdOutput = startup.hStdError = log;
				startup.hStdInput = nullptr;
			}
		}
		else
		{
			// Its own console window that doesn't take focus from the game starting.
			flags |= CREATE_NEW_CONSOLE;
			startup.dwFlags |= STARTF_USESHOWWINDOW;
			startup.wShowWindow = settings.window == 1 ? SW_SHOWMINNOACTIVE : SW_SHOWNOACTIVATE;
		}

		PROCESS_INFORMATION process{};
		const BOOL started = CreateProcessW(python.c_str(), command.data(), nullptr, nullptr,
			log != INVALID_HANDLE_VALUE, flags, nullptr, dir.c_str(), &startup, &process);
		if (log != INVALID_HANDLE_VALUE)
			CloseHandle(log);  // the child has its own copy
		if (!started)
		{
			_ERROR("autostart: could not start %s (error %lu)", Shown(command).c_str(), GetLastError());
			return;
		}

		bool bound = false;
		if (settings.closeWithGame)
		{
			g_job = g_job ? g_job : KillOnCloseJob();
			bound = g_job && AssignProcessToJobObject(g_job, process.hProcess);
			if (!bound)
				_WARNING("autostart: could not tie the companion to the game (error %lu): close it yourself "
					"after playing", GetLastError());
		}
		ResumeThread(process.hThread);
		CloseHandle(process.hThread);
		CloseHandle(process.hProcess);
		_MESSAGE("autostart: started %s in %s (pid %lu)%s", Shown(command).c_str(), Narrow(dir.wstring()).c_str(),
			process.dwProcessId, bound ? ", it closes with the game" : "");
	}
}
