//  SPDX-License-Identifier: MIT
//
//  ES-DE Frontend
//  MadLaunchSetup.h  (deck-patches)
//
//  "This game isn't set up for your controller": the question asked right before a
//  Sega Lindbergh game starts. Its loader binds controls to a controller by NAME, so
//  a game mapped for one pad starts and then ignores every other one, with nothing on
//  screen to say why.
//
//  The answer comes from the launcher scripts (lib/lindbergh_setup.py). Everything
//  short of a clear "no" launches the game as usual: scripts too old to know the
//  question, a crash, a timeout, a reply that does not parse. That is also why this
//  needs no MAD_SCRIPTS_MIN_REV bump.
//

#ifndef ES_APP_GUIS_MAD_MAD_LAUNCH_SETUP_H
#define ES_APP_GUIS_MAD_MAD_LAUNCH_SETUP_H

#include "guis/mad/MadJson.h"

#include <string>
#include <utility>
#include <vector>

class FileData;

namespace MadLaunchSetup
{
    struct Reply {
        std::string titleId;
        std::string who; // "your DualSense", or "any connected controller"
        std::vector<std::pair<std::string, std::string>> pads; // loader tag, label
        // A layout another controller has for this game that would fit as is. Empty = none.
        std::string layoutFrom;
        std::string layoutLabel; // "DualShock 4"
        std::string layoutOnlyFor; // "your DualSense", when it does not help every connected one

        bool hasLayout() const { return !layoutLabel.empty(); }
    };

    // True only for a clear "not set up" that names the game and at least one controller.
    inline bool parseReply(const std::string& line, Reply& reply)
    {
        rapidjson::Document doc;
        if (!MadJson::parseLine(line, doc))
            return false;
        const rapidjson::Value& ready {MadJson::getMember(doc, "ready")};
        if (!ready.IsBool() || ready.GetBool())
            return false;

        Reply parsed;
        parsed.titleId = MadJson::getString(doc, "titleid");
        parsed.who = MadJson::getString(doc, "who");
        const rapidjson::Value& pads {MadJson::getMember(doc, "pads")};
        if (pads.IsArray()) {
            for (rapidjson::SizeType i {0}; i < pads.Size(); ++i) {
                const std::string tag {MadJson::getString(pads[i], "tag")};
                if (!tag.empty())
                    parsed.pads.emplace_back(tag, MadJson::getString(pads[i], "label", tag));
            }
        }
        if (parsed.titleId.empty() || parsed.who.empty() || parsed.pads.empty())
            return false;

        const rapidjson::Value& layout {MadJson::getMember(doc, "layout")};
        const std::string from {MadJson::getString(layout, "from")};
        if (!from.empty()) {
            parsed.layoutFrom = from;
            parsed.layoutLabel = MadJson::getString(layout, "label");
            parsed.layoutOnlyFor = MadJson::getString(layout, "only_for");
        }
        reply = parsed;
        return true;
    }

    // One shell word, whatever is in it: controller tags come from the name a device reports.
    inline std::string shellQuote(const std::string& text)
    {
        std::string quoted {"'"};
        for (const char c : text) {
            if (c == '\'')
                quoted += "'\\''";
            else
                quoted += c;
        }
        return quoted + "'";
    }

    // Asks about `game` and, if it is not set up, opens the dialog and returns true: the caller
    // must not launch. The dialog's own buttons launch it later. False = launch as usual.
    bool intercept(FileData* game);
} // namespace MadLaunchSetup

#endif // ES_APP_GUIS_MAD_MAD_LAUNCH_SETUP_H
