//  SPDX-License-Identifier: MIT
//
//  ES-DE Frontend
//  MadLaunchSetup.cpp  (deck-patches)
//

#include "guis/mad/MadLaunchSetup.h"

#include "FileData.h"
#include "Log.h"
#include "SystemData.h"
#include "UIModeController.h"
#include "Window.h"
#include "guis/GuiMsgBox.h"
#include "guis/mad/GuiMadPanel.h"
#include "guis/mad/MadScripts.h"
#include "utils/FileSystemUtil.h"
#include "utils/StringUtil.h"
#include "views/GamelistView.h"
#include "views/ViewController.h"

#include <array>
#include <cstdio>
#include <functional>
#include <memory>
#include <sys/wait.h>

namespace
{
    // Runs lib.lindbergh_setup: true if it exited 0, with its first line of output. Blocks the UI
    // for up to about a second; `timeout` bounds the worst case.
    bool runScript(const std::string& arguments, std::string& firstLine)
    {
        firstLine.clear();
        const std::string dir {MadScripts::launchersDir()};
        if (!Utils::FileSystem::exists(dir + "/lib/lindbergh_setup.py"))
            return false;
        const std::string command {"cd " + MadLaunchSetup::shellQuote(dir) +
                                   " && timeout -k 1 3 python3 -m lib.lindbergh_setup " +
                                   arguments + " 2>/dev/null"};
        FILE* pipe {popen(command.c_str(), "r")};
        if (pipe == nullptr)
            return false;
        std::string output;
        std::array<char, 512> buffer {};
        while (fgets(buffer.data(), static_cast<int>(buffer.size()), pipe) != nullptr)
            output += buffer.data();
        const int status {pclose(pipe)};
        firstLine = output.substr(0, output.find('\n'));
        return status != -1 && WIFEXITED(status) && WEXITSTATUS(status) == 0;
    }

    // The gamelist on screen, or nullptr (a screensaver launch can start from the system view).
    std::shared_ptr<GamelistView> currentGamelist()
    {
        ViewController* views {ViewController::getInstance()};
        if (views->getState().viewing != ViewController::ViewMode::GAMELIST)
            return nullptr;
        return views->getGamelistView(views->getState().getSystem());
    }

    FileData* selectedEntry()
    {
        const std::shared_ptr<GamelistView> gamelist {currentGamelist()};
        return gamelist == nullptr ? nullptr : gamelist->getCursor();
    }

    // What GamelistBase::input() does around a launch: quiet the view, and wake it if refused.
    void launch(FileData* game, const bool skipSetupCheck)
    {
        ViewController* views {ViewController::getInstance()};
        views->pauseViewVideos();
        views->cancelViewTransitions();
        if (const std::shared_ptr<GamelistView> gamelist {currentGamelist()})
            gamelist->stopListScrolling();
        if (!views->triggerGameLaunch(game, skipSetupCheck))
            views->startViewVideos();
    }

    // A press made while the script had the UI blocked was not an answer to this dialog.
    // GuiMsgBox and not MadMsgBox: a game started from a keyboard must be answerable from it, and
    // lightgun games (whose guns type) never get here.
    void showDialog(GuiMsgBox* dialog)
    {
        Window::getInstance()->flushPendingPresses();
        Window::getInstance()->pushGui(dialog);
    }

    void openSetup(FileData* game, const MadLaunchSetup::Reply& reply)
    {
        // The entry the launch came from. Not always `game`: a folder link launches a child.
        FileData* selected {selectedEntry()};
        GuiMadPanel::LaunchTarget target;
        target.titleId = reply.titleId;
        target.gameName = game->getSourceFileData()->metadata.get("name");
        if (reply.pads.size() == 1) {
            target.padTag = reply.pads.front().first;
            target.padLabel = reply.pads.front().second;
        }
        target.play = [game, selected] {
            // A lot can happen while MAD is open. `game` is only compared, never read, until the
            // list still shows the entry it was started from.
            FileData* now {selectedEntry()};
            if (now == nullptr || (now != game && now != selected)) {
                LOG(LogWarning) << "MadLaunchSetup: the selected game changed, not launching";
                return;
            }
            launch(game, false); // asks again, so leaving without mapping anything is caught
        };
        GuiMadPanel* panel {new GuiMadPanel("standalones")};
        panel->setLaunchTarget(target);
        Window::getInstance()->pushGui(panel);
    }
} // namespace

bool MadLaunchSetup::intercept(FileData* game)
{
    FileData* source {game->getSourceFileData()};
    if (source->getSystem()->getName() != "lindbergh")
        return false;
    // Kid and kiosk mode keep MAD out of reach, so there is nothing to offer.
    if (!UIModeController::getInstance()->isUIModeFull())
        return false;

    std::string line;
    Reply reply;
    if (!runScript("check " + shellQuote(source->getPath()), line) || !parseReply(line, reply)) {
        LOG(LogDebug) << "MadLaunchSetup: launching as usual, check said \"" << line << "\"";
        return false;
    }

    const std::string name {source->metadata.get("name")};
    LOG(LogInfo) << "MadLaunchSetup: \"" << name << "\" isn't set up for " << reply.who
                 << (reply.hasLayout() ? ", offering the " + reply.layoutLabel + " layout" : "");

    const std::function<void()> setUp {[game, reply] { openSetup(game, reply); }};
    const std::function<void()> playAnyway {[game] {
        LOG(LogInfo) << "MadLaunchSetup: play anyway";
        launch(game, true);
    }};
    std::string text {name + " isn't set up for " + reply.who + "."};

    if (!reply.hasLayout()) {
        showDialog(new GuiMsgBox(text, "SET UP CONTROLS", setUp, "PLAY ANYWAY", playAnyway,
                                 "CANCEL", nullptr));
        return true;
    }
    if (!reply.layoutOnlyFor.empty())
        text += "\n\nThe " + reply.layoutLabel + " layout only fits " + reply.layoutOnlyFor + ".";

    const std::function<void()> useLayout {[game, source, reply, setUp] {
        std::string ignored;
        const bool copied {runScript("copy " + shellQuote(source->getPath()) + " " +
                                         shellQuote(reply.layoutFrom),
                                     ignored)};
        LOG(LogInfo) << "MadLaunchSetup: " << reply.layoutLabel << " layout"
                     << (copied ? " saved" : " could NOT be saved");
        if (copied)
            launch(game, true);
        else
            showDialog(new GuiMsgBox("That layout couldn't be saved. Is the controller still on?",
                                     "SET UP CONTROLS", setUp, "CANCEL", nullptr));
    }};
    showDialog(new GuiMsgBox(text, "USE " + Utils::String::toUpper(reply.layoutLabel) + " LAYOUT",
                             useLayout, "SET UP CONTROLS", setUp, "PLAY ANYWAY", playAnyway,
                             "CANCEL", nullptr));
    return true;
}
