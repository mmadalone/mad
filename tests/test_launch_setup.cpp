//  SPDX-License-Identifier: MIT
//
//  ES-DE Frontend
//  test_launch_setup.cpp  (deck-patches)
//
//  MadLaunchSetup sits in front of a game launch, so what matters most is what it does
//  with a reply it does not like: nothing. Only a clear "not set up" may open the dialog.
//
//  Run:  cmake -DMAD_TESTS=on . && make -j4 mad-tests && ./tests/mad-tests -ts=launch-setup
//

#include "doctest/doctest.h"

#include "guis/mad/MadLaunchSetup.h"

TEST_SUITE_BEGIN("launch-setup");

TEST_CASE("the reply lib/lindbergh_setup.py really sends")
{
    MadLaunchSetup::Reply reply;
    REQUIRE(MadLaunchSetup::parseReply(
        R"({"ready": false, "titleid": "id4", "who": "your DualSense", "pads": )"
        R"([{"tag": "DUALSENSE_WIRELESS_CONTROLLER", "label": "DualSense"}], "layout": )"
        R"({"from": "WIRELESS_CONTROLLER", "label": "DualShock 4", )"
        R"("only_for": "your DualSense"}})",
        reply));
    CHECK(reply.titleId == "id4");
    CHECK(reply.who == "your DualSense");
    REQUIRE(reply.pads.size() == 1);
    CHECK(reply.pads[0].first == "DUALSENSE_WIRELESS_CONTROLLER");
    CHECK(reply.pads[0].second == "DualSense");
    CHECK(reply.hasLayout());
    CHECK(reply.layoutFrom == "WIRELESS_CONTROLLER");
    CHECK(reply.layoutLabel == "DualShock 4");
    CHECK(reply.layoutOnlyFor == "your DualSense");
}

TEST_CASE("no layout, or half of one, means no layout button")
{
    MadLaunchSetup::Reply reply;
    const std::string head {
        R"({"ready": false, "titleid": "vf5", "who": "x", "pads": [{"tag": "A"}, {"tag": "B"}])"};
    REQUIRE(MadLaunchSetup::parseReply(head + "}", reply));
    CHECK_FALSE(reply.hasLayout());
    CHECK(reply.pads.size() == 2);
    CHECK(reply.pads[0].second == "A"); // no label: the tag stands in
    for (const std::string layout :
         {R"("nonsense")", R"({})", R"({"label": "L"})", R"({"from": "A"})", "null"}) {
        CAPTURE(layout);
        REQUIRE(MadLaunchSetup::parseReply(head + R"(, "layout": )" + layout + "}", reply));
        CHECK_FALSE(reply.hasLayout());
    }
}

TEST_CASE("everything else launches the game")
{
    for (const std::string line :
         {"", "{", "null", "[]", "Traceback (most recent call last):", R"({"ready": true})", R"({})",
          R"({"ready": "false", "titleid": "a", "who": "b", "pads": [{"tag": "c"}]})",
          R"({"ready": 0, "titleid": "a", "who": "b", "pads": [{"tag": "c"}]})",
          R"({"ready": false})", R"({"ready": false, "titleid": "a", "who": "b"})",
          R"({"ready": false, "titleid": "a", "who": "b", "pads": []})",
          R"({"ready": false, "titleid": "a", "who": "b", "pads": [{"label": "no tag"}, 7]})",
          R"({"ready": false, "titleid": "a", "pads": [{"tag": "c"}]})",
          R"({"ready": false, "who": "b", "pads": [{"tag": "c"}]})"}) {
        CAPTURE(line);
        MadLaunchSetup::Reply reply;
        reply.titleId = "untouched";
        CHECK_FALSE(MadLaunchSetup::parseReply(line, reply));
        CHECK(reply.titleId == "untouched");
    }
}

TEST_CASE("shell quoting survives a hostile controller name")
{
    CHECK(MadLaunchSetup::shellQuote("") == "''");
    CHECK(MadLaunchSetup::shellQuote("/a b/$(x)`y`;z") == "'/a b/$(x)`y`;z'");
    CHECK(MadLaunchSetup::shellQuote("it's") == "'it'\\''s'");
}

TEST_SUITE_END();
