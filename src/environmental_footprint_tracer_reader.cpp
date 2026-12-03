/*
 * Environmental Trace Reader Implementation
 * src/environmental_footprint_tracer_reader.cpp
 */

#include "environmental_footprint_tracer_reader.hpp"

#include <simgrid/s4u.hpp>
#include <simgrid/plugins/environmental_footprint.h>

#include "context.hpp"

#include <cmath>
#include <fstream>
#include <sstream>
#include <iostream>
#include <stdexcept>
#include <queue>

static const std::string ADDITIONAL_EMBODIED_CARBON = "additional_embodied_carbon"; // g CO2e
static const std::string ADDITIONAL_EMBODIED_WATER  = "additional_embodied_water";  // L

static simgrid::s4u::NetZone* find_zone_by_name(const std::string& name) {
    std::queue<simgrid::s4u::NetZone*> q;
    q.push(simgrid::s4u::Engine::get_instance()->get_netzone_root());
    while (!q.empty()) {
        auto* z = q.front(); q.pop();
        if (z->get_name() == name) return z;
        for (auto* child : z->get_children()) q.push(child);
    }
    return nullptr;
}

static bool is_embodied_addition(const std::string& property)
{
    return property == ADDITIONAL_EMBODIED_CARBON || property == ADDITIONAL_EMBODIED_WATER;
}

/**
 * @brief Schedules a hardware replacement: after `delay` seconds, adds `amount` of embodied carbon (g CO2e) or water (L)
 *        to the named host only. Unlike intensity rows, the target is a host, not a zone.
 */
static void schedule_embodied_addition(const std::string& host_name, const std::string& property,
                                       const std::string& amount_str, double delay)
{
    simgrid::s4u::Host* host = simgrid::s4u::Host::by_name_or_null(host_name);
    xbt_assert(host != nullptr, "env trace: '%s' is not a host name (%s rows target a host)",
               host_name.c_str(), property.c_str());

    double amount = std::stod(amount_str);
    xbt_assert(std::isfinite(amount) && amount >= 0,
               "env trace: %s for host '%s' must be a finite non-negative amount, got '%s'",
               property.c_str(), host_name.c_str(), amount_str.c_str());

    bool is_carbon = (property == ADDITIONAL_EMBODIED_CARBON);
    host->add_actor(
        "env_host_add_" + host_name,
        [delay, host, is_carbon, amount]() {
            simgrid::s4u::this_actor::sleep_for(delay);
            if (is_carbon)
                sg_host_add_carbon_embodied_footprint(host, amount);
            else
                sg_host_add_water_embodied_footprint(host, amount);
        }
    );
}

EnvironmentalTraceReader::EnvironmentalTraceReader(const std::string& filename, BatsimContext* context)
    : _context(context)
{
    read_trace(filename);
}

void EnvironmentalTraceReader::read_trace(const std::string& filename) 
{
    std::ifstream file(filename);
    if (!file.is_open()) {
        throw std::runtime_error("EnvironmentalTraceReader: Could not open file " + filename);
    }

    std::string line;
    std::getline(file, line); // Skip header

    while (std::getline(file, line)) {
        auto tokens = split_csv_line(line);
        if (tokens.size() < 4) continue;

        try {
            double timestamp = std::stod(tokens[0]);
            std::string host_name = tokens[1];
            std::string property_to_update = tokens[2];
            std::string new_values_str = tokens[3];

            double delay = timestamp - simgrid::s4u::Engine::get_clock();
            if (delay < 0) delay = 0;

            if (is_embodied_addition(property_to_update)) {
                schedule_embodied_addition(host_name, property_to_update, new_values_str, delay);
                continue;
            }

            simgrid::s4u::NetZone* zone = find_zone_by_name(host_name);
            xbt_assert(zone != nullptr,
                "env trace: '%s' is not a zone name", host_name.c_str());
            auto hosts = zone->get_all_hosts();

            std::string zone_name = host_name;
            simgrid::s4u::Actor::create(
                "env_zone_upd_" + zone_name,
                hosts[0],
                [delay, hosts, property_to_update, new_values_str]() {
                    simgrid::s4u::this_actor::sleep_for(delay);
                    for (auto* h : hosts)
                        EnvironmentalTraceReader::apply_update(h, property_to_update, new_values_str);
                }
            );

        } catch (const std::exception& e) {
            // Skipping a replacement would silently change the embodied totals, so those rows abort instead.
            xbt_assert(!is_embodied_addition(tokens[2]),
                "env trace: invalid hardware replacement row '%s': %s", line.c_str(), e.what());
            std::cerr << "Error parsing environmental trace line: " << line
                      << "\nReason: " << e.what() << std::endl;
        }
    }
    
    file.close();
}

void EnvironmentalTraceReader::apply_update(simgrid::s4u::Host* host, const std::string& property_to_update, const std::string& new_values_str) 
{
    try {
        double new_val = std::stod(new_values_str);

        if (property_to_update == "carbon_intensity") {
            sg_host_set_carbon_intensity(host, new_val);
        }
        else if (property_to_update == "water_intensity") {
            sg_host_set_water_intensity(host, new_val);
        }
        else if (property_to_update == "wue") {
            sg_host_set_wue(host, new_val);
        }
        else if (property_to_update == "pue") {
            sg_host_set_pue(host, new_val);
        }
        else {
            std::cerr << "Warning: Unknown property in trace: " << property_to_update << std::endl;
        }
    } catch (const std::exception& e) {
        std::cerr << "Error applying trace update: Invalid numeric value '" << new_values_str 
                  << "' for property '" << property_to_update << "'. Reason: " << e.what() << std::endl;
    }
}

std::vector<std::string> EnvironmentalTraceReader::split_csv_line(const std::string& line) {
    std::vector<std::string> tokens;
    std::string token;
    std::istringstream tokenStream(line);

    while (std::getline(tokenStream, token, ',')) {
        if (!token.empty() && token.front() == '"') token.erase(0, 1);
        if (!token.empty() && token.back() == '"') token.pop_back();
        tokens.push_back(token);
    }

    return tokens;
}