"""Native Streamlit charts; all charts are based on filtered execution instances."""
import pandas as pd
import streamlit as st


def _comparison(cycles):
    grouped = cycles.groupby('execution_type', dropna=False)[['total_planned', 'total_executed']].sum()
    return grouped.rename(columns={'total_planned': 'Planned', 'total_executed': 'Executed'})


def show_charts(cycles, current):
    if cycles.empty:
        st.info('No cycles match the selected filters.')
        return
    left, right = st.columns(2)
    with left:
        st.markdown('**Manual and automation**')
        st.bar_chart(_comparison(cycles), color=['#98A7BD', '#2D6CDF'])
    with right:
        st.markdown('**Current execution status**')
        status = current['status'].value_counts().rename_axis('Status').rename('Instances') if not current.empty else pd.Series(dtype='int64')
        if status.empty:
            st.caption('No planned execution instances in this selection.')
        else:
            st.bar_chart(status, color='#2D6CDF')
    left, right = st.columns(2)
    with left:
        st.markdown('**Track progress**')
        grouped = cycles.groupby('track', dropna=False)[['total_planned', 'total_executed']].sum()
        st.bar_chart(grouped.rename(columns={'total_planned': 'Planned', 'total_executed': 'Executed'}), color=['#98A7BD', '#2D6CDF'])
    with right:
        st.markdown('**Firmware progress**')
        grouped = cycles.assign(firmware=cycles['firmware'].replace('', 'Unspecified').fillna('Unspecified')).groupby('firmware')[['total_planned', 'total_executed']].sum()
        st.bar_chart(grouped.rename(columns={'total_planned': 'Planned', 'total_executed': 'Executed'}), color=['#98A7BD', '#2D6CDF'])
    st.markdown('**Test-cycle execution coverage**')
    coverage = cycles.set_index('key')[['total_planned', 'total_executed']].rename(columns={'total_planned': 'Planned', 'total_executed': 'Executed'})
    st.bar_chart(coverage, color=['#98A7BD', '#2D6CDF'])
