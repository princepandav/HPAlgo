# -*- coding: utf-8 -*-
"""
HP Algo - Component: Dual-Panel Interactive DEX vs Price Action Visualizer
Author & Lead Quant: Prince Pandav
Document Reference: Macro Greeks Structural Architecture & Institutional Capital Flow

Generates interactive Plotly HTML dashboards visualizing:
  - Panel 1: NIFTY Spot Price Action with Fortress Support/Resistance & Absorption Badges
  - Panel 2: Individual Call DEX, Put DEX, and Net Writer DEX (₹ Crores)
  - Panel 3: Active Capital Injection (Delta OI * Delta) vs. Passive Drift
"""

import os
from typing import List, Optional
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from .dex_macro_engine import MacroDEXSnapshot


def generate_dex_interactive_dashboard(
    snapshots: List[MacroDEXSnapshot],
    output_html_path: str = "dex_price_action_chart.html",
    title: str = "NIFTY Dual-Engine: Macro DEX Capital Deployment & Absorption Map"
) -> str:
    """
    Renders an interactive high-performance 3-panel dashboard:
      Row 1 (50%): Spot Price with Fortress Support/Resistance walls & Absorption Badges
      Row 2 (30%): Call DEX (₹ Cr), Put DEX (₹ Cr), Net Writer DEX (₹ Cr)
      Row 3 (20%): Active Capital Injection (₹ Cr)
    """
    if not snapshots:
        raise ValueError("Cannot generate chart from empty snapshot list")

    times = [s.timestamp for s in snapshots]
    spots = [s.spot_price for s in snapshots]
    call_dex = [s.total_call_dex_cr for s in snapshots]
    put_dex = [s.total_put_dex_cr for s in snapshots]
    net_dex = [s.net_writer_dex_cr for s in snapshots]
    fortress_supp = [s.fortress_support_strike for s in snapshots]
    fortress_res = [s.fortress_resistance_strike for s in snapshots]
    active_inj = [s.active_delta_injection_cr for s in snapshots]
    elasticity = [s.absorption_elasticity for s in snapshots]
    regimes = [s.absorption_regime for s in snapshots]

    # Create 3-row synchronized subplot figure
    fig = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.50, 0.30, 0.20],
        subplot_titles=(
            "NIFTY Spot Price Action vs. Institutional Fortress Walls",
            "Macro Delta Exposure (DEX): Capital Committed by Writers (₹ Crores)",
            "Active Capital Injection: Real Institutional Footprint vs. Passive Drift (₹ Crores)"
        )
    )

    # --------------------------------------------------------------------------
    # Panel 1: Spot Price Action, Fortress S/R, & Absorption Badges
    # --------------------------------------------------------------------------
    # Spot Price Line
    fig.add_trace(
        go.Scatter(
            x=times,
            y=spots,
            mode="lines+markers",
            name="NIFTY Spot Price",
            line=dict(color="#00e5ff", width=2.5),
            marker=dict(size=4),
            hovertemplate="Time: %{x|%H:%M}<br>Spot: %{y:.1f} pts<extra></extra>"
        ),
        row=1, col=1
    )

    # Fortress Support Floor
    fig.add_trace(
        go.Scatter(
            x=times,
            y=fortress_supp,
            mode="lines",
            name="Fortress Support Strike",
            line=dict(color="#00e676", width=1.5, dash="dash"),
            hovertemplate="Fortress Support: %{y:.0f}<extra></extra>"
        ),
        row=1, col=1
    )

    # Fortress Resistance Ceiling
    fig.add_trace(
        go.Scatter(
            x=times,
            y=fortress_res,
            mode="lines",
            name="Fortress Resistance Strike",
            line=dict(color="#ff1744", width=1.5, dash="dash"),
            hovertemplate="Fortress Resistance: %{y:.0f}<extra></extra>"
        ),
        row=1, col=1
    )

    # Overlay Regime Markers on Spot Chart
    bull_abs_times = [times[i] for i, r in enumerate(regimes) if r == "BULLISH_ABSORPTION"]
    bull_abs_spots = [spots[i] for i, r in enumerate(regimes) if r == "BULLISH_ABSORPTION"]
    if bull_abs_times:
        fig.add_trace(
            go.Scatter(
                x=bull_abs_times,
                y=bull_abs_spots,
                mode="markers",
                name="Bullish Absorption (Floor Defense)",
                marker=dict(symbol="triangle-up", size=13, color="#00e676", line=dict(color="#ffffff", width=1.5)),
                hovertemplate="<b>BULLISH ABSORPTION</b><br>Spot: %{y:.1f}<extra></extra>"
            ),
            row=1, col=1
        )

    bear_abs_times = [times[i] for i, r in enumerate(regimes) if r == "BEARISH_ABSORPTION"]
    bear_abs_spots = [spots[i] for i, r in enumerate(regimes) if r == "BEARISH_ABSORPTION"]
    if bear_abs_times:
        fig.add_trace(
            go.Scatter(
                x=bear_abs_times,
                y=bear_abs_spots,
                mode="markers",
                name="Bearish Absorption (Bull Trap)",
                marker=dict(symbol="triangle-down", size=13, color="#ff1744", line=dict(color="#ffffff", width=1.5)),
                hovertemplate="<b>BEARISH ABSORPTION (TRAP)</b><br>Spot: %{y:.1f}<extra></extra>"
            ),
            row=1, col=1
        )

    true_bull_times = [times[i] for i, r in enumerate(regimes) if r == "TRUE_BULLISH_EXPANSION"]
    true_bull_spots = [spots[i] for i, r in enumerate(regimes) if r == "TRUE_BULLISH_EXPANSION"]
    if true_bull_times:
        fig.add_trace(
            go.Scatter(
                x=true_bull_times,
                y=true_bull_spots,
                mode="markers",
                name="True Bullish Expansion",
                marker=dict(symbol="star", size=11, color="#76ff03", line=dict(color="#000000", width=1)),
                hovertemplate="<b>TRUE BULLISH EXPANSION</b><br>Spot: %{y:.1f}<extra></extra>"
            ),
            row=1, col=1
        )

    # --------------------------------------------------------------------------
    # Panel 2: Individual Call DEX, Put DEX, and Net Writer DEX
    # --------------------------------------------------------------------------
    # Put DEX (Green)
    fig.add_trace(
        go.Scatter(
            x=times,
            y=put_dex,
            mode="lines",
            name="Put Writer Capital (₹ Cr)",
            line=dict(color="#00e676", width=2),
            hovertemplate="Put DEX: Rs. %{y:,.0f} Cr<extra></extra>"
        ),
        row=2, col=1
    )

    # Call DEX (Red)
    fig.add_trace(
        go.Scatter(
            x=times,
            y=call_dex,
            mode="lines",
            name="Call Writer Capital (₹ Cr)",
            line=dict(color="#ff5252", width=2),
            hovertemplate="Call DEX: Rs. %{y:,.0f} Cr<extra></extra>"
        ),
        row=2, col=1
    )

    # Net Writer DEX (White Line with Fill)
    fig.add_trace(
        go.Scatter(
            x=times,
            y=net_dex,
            mode="lines",
            name="Net Writer DEX (Put - Call ₹ Cr)",
            line=dict(color="#ffd600", width=2.5),
            fill="tozeroy",
            fillcolor="rgba(255, 214, 0, 0.15)",
            hovertemplate="Net Writer DEX: Rs. %{y:+,.0f} Cr<extra></extra>"
        ),
        row=2, col=1
    )

    # Zero Line for Panel 2
    fig.add_hline(y=0.0, line=dict(color="#757575", width=1, dash="dot"), row=2, col=1)

    # --------------------------------------------------------------------------
    # Panel 3: Active Capital Injection (dOI * Delta)
    # --------------------------------------------------------------------------
    bar_colors = ["#00e676" if v >= 0 else "#ff1744" for v in active_inj]
    fig.add_trace(
        go.Bar(
            x=times,
            y=active_inj,
            name="Active Delta Injection (₹ Cr)",
            marker=dict(color=bar_colors),
            hovertemplate="Active Delta Injection: Rs. %{y:+,.0f} Cr<br>E_Abs: %{text}<extra></extra>",
            text=[f"{e:+.1f}" for e in elasticity]
        ),
        row=3, col=1
    )
    fig.add_hline(y=0.0, line=dict(color="#757575", width=1, dash="solid"), row=3, col=1)
    fig.add_hline(y=300.0, line=dict(color="#00e676", width=1, dash="dot"), row=3, col=1)
    fig.add_hline(y=-300.0, line=dict(color="#ff1744", width=1, dash="dot"), row=3, col=1)

    # --------------------------------------------------------------------------
    # Layout & Dark Institutional Styling
    # --------------------------------------------------------------------------
    fig.update_layout(
        title=dict(text=title, font=dict(size=18, color="#ffffff")),
        template="plotly_dark",
        paper_bgcolor="#121820",
        plot_bgcolor="#171f2a",
        hovermode="x unified",
        margin=dict(l=60, r=40, t=80, b=40),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="center",
            x=0.5,
            font=dict(size=11)
        ),
        height=950
    )

    fig.update_yaxes(title_text="Spot (pts)", row=1, col=1, gridcolor="#263238")
    fig.update_yaxes(title_text="DEX (₹ Cr)", row=2, col=1, gridcolor="#263238")
    fig.update_yaxes(title_text="Active Flow (₹ Cr)", row=3, col=1, gridcolor="#263238")
    fig.update_xaxes(gridcolor="#263238")

    abs_path = os.path.abspath(output_html_path)
    fig.write_html(abs_path, include_plotlyjs="cdn")
    return abs_path
