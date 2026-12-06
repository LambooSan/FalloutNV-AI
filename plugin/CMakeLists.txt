cmake_minimum_required(VERSION 3.24)
project(FNVAI LANGUAGES C CXX)

# Fallout New Vegas is a 32-bit process, so the plugin must be built for Win32.
if(NOT CMAKE_SIZEOF_VOID_P EQUAL 4)
    message(FATAL_ERROR "Configure with -A Win32: FalloutNV.exe is 32-bit.")
endif()

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

set(XNVSE_DIR ${CMAKE_CURRENT_SOURCE_DIR}/external/xNVSE)

# Where `cmake --install` copies the DLL. Override with -DFNV_DIR=...
set(FNV_DIR "D:/Game/FNVEE" CACHE PATH "Fallout New Vegas install directory")

# --- xNVSE "common" utility library -----------------------------------------
file(GLOB XNVSE_COMMON_SOURCES ${XNVSE_DIR}/common/*.cpp)
add_library(xnvse_common STATIC ${XNVSE_COMMON_SOURCES})
target_include_directories(xnvse_common PUBLIC ${XNVSE_DIR} ${XNVSE_DIR}/nvse)
target_compile_options(xnvse_common PRIVATE /FIcommon/IPrefix.h /W0)
target_compile_definitions(xnvse_common PUBLIC WIN32 _WINDOWS _CRT_SECURE_NO_WARNINGS)

# --- The subset of xNVSE game wrappers that plugins compile in ---------------
set(XNVSE_GAME_SOURCES
    GameAPI.cpp GameBSExtraData.cpp GameData.cpp GameExtraData.cpp GameForms.cpp
    GameOSDepend.cpp GameObjects.cpp GameProcess.cpp GameRTTI.cpp GameScript.cpp
    GameSettings.cpp GameTasks.cpp GameTiles.cpp GameTypes.cpp GameUI.cpp NiTypes.cpp
    SafeWrite.cpp Utilities.cpp containers.cpp printf.cpp utility.cpp
)
list(TRANSFORM XNVSE_GAME_SOURCES PREPEND ${XNVSE_DIR}/nvse/nvse/)

# --- The plugin ---------------------------------------------------------------
add_library(FNVAI SHARED
    src/main.cpp
    src/Audio.cpp
    src/AutoStart.cpp
    src/Bridge.cpp
    src/Coop.cpp
    src/GameContext.cpp
    src/exports.def
    ${XNVSE_GAME_SOURCES}
)
target_include_directories(FNVAI PRIVATE src ${XNVSE_DIR}/nvse/nvse external)
target_compile_definitions(FNVAI PRIVATE RUNTIME RUNTIME_VERSION=0x040020D0)
# xNVSE sources expect its prefix header force-included everywhere.
target_compile_options(FNVAI PRIVATE /FInvse/prefix.h /utf-8 /MP /permissive- /Zc:preprocessor-)
set_source_files_properties(${XNVSE_GAME_SOURCES} PROPERTIES COMPILE_OPTIONS "/W0")
target_link_libraries(FNVAI PRIVATE xnvse_common ws2_32 xaudio2)

install(TARGETS FNVAI RUNTIME DESTINATION "${FNV_DIR}/Data/NVSE/Plugins")
install(FILES $<TARGET_PDB_FILE:FNVAI> DESTINATION "${FNV_DIR}/Data/NVSE/Plugins" OPTIONAL)
# The bedroll recipe hunters teach (companion/tools/build_camping_esp.py; Russian texts, --lang en for English).
# Optional: enable it in the load order to have it; without it a companion's bedroll comes from nowhere.
install(FILES "${CMAKE_CURRENT_SOURCE_DIR}/dist/FNVAI_Camping.esp" DESTINATION "${FNV_DIR}/Data")
# Only installed the first time, so local edits to the INI survive reinstalls.
install(CODE "
    if(NOT EXISTS \"${FNV_DIR}/Data/NVSE/Plugins/FNVAI.ini\")
        file(INSTALL \"${CMAKE_CURRENT_SOURCE_DIR}/dist/FNVAI.ini\" DESTINATION \"${FNV_DIR}/Data/NVSE/Plugins\")
    endif()
")
