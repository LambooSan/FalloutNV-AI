#pragma once

#include <cstdint>
#include <filesystem>
#include <string>

// Starting the companion (or `fnvai relay`) together with the game: [AutoStart] in FNVAI.ini.
//
// Runs `<Dir>\.venv\Scripts\python.exe -X utf8 <Args>` in <Dir>, unless something already listens on
// the companion's port (started by hand, or another game's). With CloseWithGame it goes into a job
// object that Windows closes with the game's process, so it ends with the game even after a crash.
namespace fnvai::autostart
{
	struct Settings
	{
		bool enabled = false;
		std::wstring dir;              // the companion folder (with .venv and config.yaml)
		std::wstring args = L"-m fnvai";
		bool closeWithGame = true;
		int window = 1;                // 0 hidden (output in <Dir>\fnvai.log), 1 minimized, 2 shown
	};

	Settings Read(const std::filesystem::path& ini);

	// `host`/`port`: where the plugin expects the companion. Only a companion on this computer is started.
	void Start(const Settings& settings, const std::string& host, std::uint16_t port);
}
