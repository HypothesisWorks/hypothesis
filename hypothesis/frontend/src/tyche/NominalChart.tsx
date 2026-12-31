import { faGear } from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { axisBottom as d3_axisBottom, axisLeft as d3_axisLeft } from "d3-axis"
import {
  scaleBand as d3_scaleBand,
  scaleLinear as d3_scaleLinear,
  scaleOrdinal as d3_scaleOrdinal,
} from "d3-scale"
import { select as d3_select } from "d3-selection"
import { is, Set } from "immutable"
import { useCallback, useEffect, useRef, useState } from "react"
import { Filter, useFilters } from "src/tyche/FilterContext"
import { TYCHE_COLOR } from "src/tyche/Tyche"
import { NOT_PRESENT_STRING, PRESENT_STRING } from "src/tyche/Tyche"
import { Observation } from "src/types/dashboard"
import { useTooltip } from "src/utils/tooltip"
import { max, sum } from "src/utils/utils"

const d3 = {
  select: d3_select,
  scaleLinear: d3_scaleLinear,
  scaleOrdinal: d3_scaleOrdinal,
  scaleBand: d3_scaleBand,
  axisBottom: d3_axisBottom,
  axisLeft: d3_axisLeft,
}

export abstract class Feature {
  abstract isSystem: boolean

  constructor(
    public key: string,
    public name: string,
  ) {}

  getValue(observation: Observation): any {
    return observation.features.get(this.name)
  }
}

export class UserFeature extends Feature {
  isSystem = false
}

export class SystemFeature extends Feature {
  isSystem = true

  constructor(
    public override key: string,
    public override name: string,
    public value: (observation: Observation) => any,
  ) {
    super(key, name)
  }

  override getValue(observation: Observation): any {
    return this.value(observation)
  }
}

type NominalChartProps = {
  feature: Feature
  observations: { raw: Observation[]; filtered: Observation[] }
}

const HORIZONTAL_BAR_FEATURE_CUTOFF = 5
const SELECTION_STROKE_WIDTH = 2.5
const MAX_LABEL_LENGTH = 16
// approximate size of the axis labels, in pixels
const LABEL_CHARACTER_WIDTH = 6
const LABEL_SPACING = 12

function truncateLabel(value: any): string {
  const label = `${value}`
  return label.length > MAX_LABEL_LENGTH
    ? `${label.slice(0, MAX_LABEL_LENGTH - 1)}…`
    : label
}

export function NominalChart({ feature, observations }: NominalChartProps) {
  const [width, setWidth] = useState(0)
  const parentRef = useCallback((element: HTMLDivElement) => {
    const resizeObserver = new ResizeObserver(([entry]) =>
      setWidth(entry.contentRect.width),
    )
    resizeObserver.observe(element)
    return () => resizeObserver.disconnect()
  }, [])
  const svgRef = useRef<SVGSVGElement>(null)
  const { filters, setFilters } = useFilters()
  const { showTooltip, hideTooltip, moveTooltip } = useTooltip()

  const filterKey = `nominal-${feature.key}`

  function getSelectedValues() {
    const nominalFilters = filters.get(filterKey) || []
    if (nominalFilters.length === 0) {
      return Set<string>()
    }

    console.assert(nominalFilters.length === 1)
    const filter = nominalFilters[0]
    return Set(filter.extraData.selectedValues)
  }

  const selectedValues = getSelectedValues()
  const filteredObservations = {
    raw: observations.raw.filter(obs => obs.status !== "gave_up"),
    filtered: observations.filtered.filter(obs => obs.status !== "gave_up"),
  }

  const onValueClick = (value: string) => {
    // we're about to replace the element which would do this when the mouse leaves it
    hideTooltip("tyche-nominal")
    let newSelection = Set<string>()

    // If clicking the same value that's already selected alone, deselect it
    if (selectedValues.equals(Set([value]))) {
      newSelection = Set()
    } else {
      // Otherwise, select just this value
      newSelection = Set([value])
    }

    let valueName
    if (newSelection.size === 1) {
      valueName = `${newSelection.first()}`
    } else {
      valueName = newSelection.map(value => `${value}`).join(" or ")
    }

    const nominalFilters = []
    if (newSelection.size > 0) {
      nominalFilters.push(
        new Filter(
          feature.name,
          valueName,
          (obs: Observation) => {
            return newSelection.some(value => {
              // like ===, but NaN is equal to itself
              return is(value, feature.getValue(obs))
            })
          },
          filterKey,
          {
            selectedValues: newSelection,
          },
        ),
      )
    }

    const newFilters = new Map(filters)
    newFilters.set(filterKey, nominalFilters)
    setFilters(newFilters)
  }

  useEffect(() => {
    if (filteredObservations.filtered.length == 0 || width === 0) {
      return
    }

    const distinctRawValues = Set<string>(
      filteredObservations.raw.map(obs => feature.getValue(obs)),
    )
    // value: count
    let data = new Map<string, number>()

    for (const observation of filteredObservations.filtered) {
      const value = feature.getValue(observation)
      data.set(value, (data.get(value) || 0) + 1)
    }
    const total = sum(Array.from(data.values()))

    data = new Map(
      [...data.entries()].sortKey(([value, _count]) => {
        if (value === PRESENT_STRING) return [0, 0]
        if (value === NOT_PRESENT_STRING) return [0, 1]
        // NaN isn't ordered, and numbers aren't ordered relative to strings
        if (Number.isNaN(value)) return [2, 0]
        return typeof value === "number" ? [1, value] : [3, `${value}`]
      }),
    )

    d3.select(svgRef.current).selectAll("*").remove()

    // the size of the longest label, at 45 degrees
    const labelSize =
      Math.max(...Array.from(data.keys()).map(value => truncateLabel(value).length)) *
        LABEL_CHARACTER_WIDTH *
        Math.SQRT1_2 +
      LABEL_SPACING
    const labelMargin = Math.max(30, labelSize)
    const height =
      distinctRawValues.size < HORIZONTAL_BAR_FEATURE_CUTOFF ? 85 : 140 + labelMargin

    const svg = d3
      .select(svgRef.current)
      .attr("width", width)
      .attr("height", height)
      .append("g")

    const showTooltipHandler = function (event: MouseEvent, d: [string, number]) {
      const [label, count] = d
      showTooltip(
        <>
          {feature.name}
          <br />
          {`${label}: ${count}`}
        </>,
        event.clientX,
        event.clientY,
        "tyche-nominal",
      )
    }

    // use a horizontally-stacked bar chart for 1-4 different feature labels,
    // and a standard histogram otherwise.
    //
    // use the number of distinct values in the unfiltered observations, so we
    // don't change up the display type on the user when they're drilling down.
    if (distinctRawValues.size < HORIZONTAL_BAR_FEATURE_CUTOFF) {
      const margin = { top: 0, right: 15, bottom: 20, left: 10 }
      const innerWidth = width - margin.left - margin.right
      const innerHeight = height - margin.top - margin.bottom

      const x = d3.scaleLinear().domain([0, 1]).range([0, innerWidth])

      const valueColorScale = d3
        .scaleOrdinal<string>()
        // use raw values so the coloring doesn't change as we drill down
        .domain(distinctRawValues.subtract([PRESENT_STRING, NOT_PRESENT_STRING]))
        .range([
          TYCHE_COLOR.PRIMARY,
          TYCHE_COLOR.ACCENT,
          TYCHE_COLOR.ACCENT2,
          TYCHE_COLOR.ACCENT3,
          TYCHE_COLOR.ACCENT4,
        ])
      const colorScale = (feature: string) => {
        if (feature === PRESENT_STRING) return TYCHE_COLOR.SUCCESS
        if (feature === NOT_PRESENT_STRING) return TYCHE_COLOR.ERROR
        return valueColorScale(feature)
      }

      const g = svg
        .append("g")
        .attr("transform", `translate(${margin.left},${margin.top})`)

      let xAccumulator = 0
      const barHeight = innerHeight - margin.bottom

      data.forEach((count, value) => {
        const barWidth = (count / total) * innerWidth
        const isSelected = selectedValues.has(value)

        // outer rect
        g.append("rect")
          .attr("x", xAccumulator)
          .attr("y", 0)
          .attr("width", barWidth)
          .attr("height", barHeight)
          .attr("fill", colorScale(value))
          .style("cursor", "pointer")
          .on("click", () => onValueClick(value))
          .on("mouseover", event => {
            showTooltipHandler(event, [value, count])
          })
          .on("mousemove", event =>
            moveTooltip(event.clientX, event.clientY, "tyche-nominal"),
          )
          .on("mouseleave", () => hideTooltip("tyche-nominal"))

        // inner rect (for inset white border when selected)
        if (isSelected) {
          g.append("rect")
            .attr("x", xAccumulator + SELECTION_STROKE_WIDTH)
            .attr("y", SELECTION_STROKE_WIDTH)
            .attr("width", barWidth - 2 * SELECTION_STROKE_WIDTH)
            .attr("height", barHeight - 2 * SELECTION_STROKE_WIDTH)
            .attr("fill", colorScale(value))
            .attr("stroke", "white")
            .attr("stroke-width", SELECTION_STROKE_WIDTH)
            .style("pointer-events", "none") // let outer rect handle all of the clicks
        }

        g.append("text")
          .attr("x", xAccumulator + barWidth / 2)
          .attr("y", barHeight / 2)
          .attr("text-anchor", "middle")
          .attr("dominant-baseline", "central")
          .attr("fill", "white")
          .text(value)
          .style("font-size", "14px")
          .style("font-weight", "bold")
          .style("pointer-events", "none") // clicking the label selects the bar
        xAccumulator += barWidth
      })

      g.append("g")
        .attr("transform", `translate(0,${barHeight})`)
        .call(d3.axisBottom(x).tickFormat(d => `${Math.round(Number(d) * 100)}%`))

      g.append("text")
        .attr("x", innerWidth / 2)
        .attr("y", barHeight + 35)
        .attr("text-anchor", "middle")
        .text("% of observations")
        .style("font-size", "13px")
    } else {
      // add some margin inset for the graph proper so the axes don't get cut off
      const margin = {
        top: 5,
        right: 5,
        bottom: labelMargin,
        left: Math.max(45, labelSize),
      }
      const innerWidth = width - margin.left - margin.right
      const innerHeight = height - margin.top - margin.bottom

      const x = d3
        .scaleBand()
        .domain(Array.from(data.keys()))
        .range([0, innerWidth])
        .padding(0.2)

      // skip labels which would overlap
      const labelInterval = Math.ceil((data.size * LABEL_SPACING) / innerWidth)

      const y = d3
        .scaleLinear()
        .domain([0, max(Array.from(data.values())) || 0])
        .range([innerHeight, 0])

      const g = svg
        .append("g")
        .attr("transform", `translate(${margin.left},${margin.top})`)

      g.selectAll(".bar")
        .data(Array.from(data.entries()))
        .enter()
        .append("rect")
        .attr("class", "bar")
        .attr("x", ([value, _count]) => x(value) || 0)
        .attr("y", ([_value, count]) => y(count))
        .attr("width", x.bandwidth())
        .attr("height", ([_value, count]) => innerHeight - y(count))
        .attr("fill", TYCHE_COLOR.PRIMARY)
        .style("cursor", "pointer")
        .on("click", function (event, [value, _count]) {
          onValueClick(value)
        })
        .on("mouseover", function (event, d) {
          showTooltipHandler(event, d)
        })
        .on("mousemove", event =>
          moveTooltip(event.clientX, event.clientY, "tyche-nominal"),
        )
        .on("mouseleave", () => hideTooltip("tyche-nominal"))

      g.selectAll(".inner-bar")
        .data(
          Array.from(data.entries()).filter(([value, _count]) =>
            selectedValues.has(value),
          ),
        )
        .enter()
        .append("rect")
        .attr("class", "inner-bar")
        .attr("x", ([value, _count]) => (x(value) || 0) + SELECTION_STROKE_WIDTH)
        .attr("y", ([_value, count]) => y(count) + SELECTION_STROKE_WIDTH)
        .attr("width", x.bandwidth() - 2 * SELECTION_STROKE_WIDTH)
        .attr(
          "height",
          ([_value, count]) => innerHeight - y(count) - 2 * SELECTION_STROKE_WIDTH,
        )
        .attr("fill", TYCHE_COLOR.PRIMARY)
        .attr("stroke", "white")
        .attr("stroke-width", SELECTION_STROKE_WIDTH)
        .style("pointer-events", "none")

      g.append("g")
        .attr("transform", `translate(0,${innerHeight})`)
        .call(
          d3
            .axisBottom(x)
            .tickValues(x.domain().filter((_, index) => index % labelInterval === 0))
            .tickFormat(truncateLabel),
        )
        .selectAll("text")
        .attr("transform", "rotate(-45)")
        .style("text-anchor", "end")

      g.append("g").call(
        d3
          .axisLeft(y)
          .tickValues(y.ticks(7).filter(Number.isInteger))
          .tickFormat(d => d.toString()),
      )

      g.append("text")
        .attr("transform", "rotate(-90)")
        .attr("y", -30)
        .attr("x", -innerHeight / 2)
        .attr("text-anchor", "middle")
        .text("Count")
        .style("font-size", "12px")
    }
  }, [
    filteredObservations,
    feature,
    hideTooltip,
    moveTooltip,
    onValueClick,
    selectedValues,
    showTooltip,
    width,
  ])

  if (filteredObservations.filtered.length == 0) {
    return null
  }

  return (
    <div>
      <div className="tyche__nominal__feature">
        {feature.isSystem && (
          <span className="tooltip">
            <FontAwesomeIcon icon={faGear} className="tyche__nominal__feature__icon" />
            <span className="tooltip__text">
              This feature is generated automatically for all tests
            </span>
          </span>
        )}
        <span className="tyche__nominal__feature__text">{feature.name}</span>
      </div>
      <div
        ref={parentRef}
        className="tyche__nominal__chart"
        // if we redraw the chart under the cursor, the old bar never gets a mouseleave
        onMouseMove={event => {
          if (!(event.target instanceof SVGRectElement)) hideTooltip("tyche-nominal")
        }}
        onMouseLeave={() => hideTooltip("tyche-nominal")}
      >
        <svg ref={svgRef} style={{ width: "100%" }}></svg>
      </div>
    </div>
  )
}
