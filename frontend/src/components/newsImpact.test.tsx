/** Tooltip naměřeného dopadu na kartě zprávy (#656, #1709): okna odrážkami, ⚠ vysvětlí i uzavírku. */
import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import type { NewsRow } from '../api/news'
import { NewsRowItem } from './NewsView'

const ROW: NewsRow = {
  id: 7,
  ts_event: '2026-10-24T13:00:00Z',
  ts_ingested: '2026-10-24T13:00:05Z',
  source: 'rss_news',
  kind: 'headline',
  category: 'FED',
  importance: 3,
  title: 'Fed speaker on Saturday',
  summary: null,
  sentiment_dir: 1,
  sentiment_score: 0.4,
  sentiment_source: 'rule',
  forecast: null,
  previous: null,
  actual: null,
  reactions_bp: { '5': 12.34, '15': '-3.5' },
}

function impactTitle(row: NewsRow): string[] {
  render(
    <NewsRowItem
      row={row}
      review={undefined}
      nowMs={Date.parse('2026-10-26T15:00:00Z')}
      onCorrect={() => undefined}
      onTopicClick={() => undefined}
    />,
  )
  return (screen.getByTestId('impact-7').getAttribute('title') ?? '').split('\n')
}

test('tooltip dopadu vypíše okna odrážkami', () => {
  expect(impactTitle({ ...ROW, reaction_contaminated: false })).toEqual([
    'Naměřený pohyb trhu v párovacím okně po zprávě:',
    '• +5 min: 12.3 bp',
    '• +15 min: -3.5 bp',
  ])
})

test('⚠ u kontaminace řekne, že odloženou reakci kazí i zpráva v uzavírce (#1709)', () => {
  const lines = impactTitle({ ...ROW, reaction_contaminated: true })
  expect(lines.slice(3)).toEqual([
    '⚠ Pohyb nejde přičíst jen téhle zprávě, do měřeného úseku spadl jiný významný event:',
    '• v okně po zprávě,',
    '• u odložené reakce (zpráva při zavřeném trhu) i v uzavírce před otevřením.',
  ])
})
