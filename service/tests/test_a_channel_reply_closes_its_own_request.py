"""A reply posted on a channel closes the replying member's own part of the channel request it names, and nobody else's."""
from service.tests._base import FastApiTestCase


class ChannelReplies(FastApiTestCase):
    def post(self, path, **body):
        response = self.client.post('/api/v1/' + path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def setUp(self):
        super().setUp()
        for channel in ('review', 'other'):
            self.post('channels', name=channel, createdBy='owner', wakePolicy='all')
        for member in ('first', 'second', 'third'):
            self.post('agents', agentId=member, role='coder', runtime='claude-code',
                      bridgeId='bridge-' + member, sessionMode='resident', runtimeConfig={'channelEnabled': True})
            for channel in ('review', 'other'):
                self.post(f'channels/{channel}/join', agentId=member)
        self.request = self.send('owner', type='request', body='Review this change')['messageId']

    def send(self, sender, channel='review', **options):
        return self.post(f'channels/{channel}/send', **{'channel': channel, 'from_agent': sender, 'type': 'response',
                                                        'body': 'Reviewed, two findings', **options})

    def answers(self, request=None):
        """Which message answered each member's part of the request; empty while it is open."""
        request = request or self.request
        contracts = self.client.get('/api/v1/contracts?category=channel&includeClosed=true&limit=100').json()['contracts']
        return {c['targetAgentId']: c['resultMessageId'] for c in contracts
                if c['messageId'] == f"{request}-{c['targetAgentId']}" and c['requireReply']}

    def unread(self, member):
        return [m['id'] for m in self.client.get(f'/api/v1/messages/inbox/{member}?peek=true').json()['messages']]

    def test_two_of_three_members_answer_and_one_part_stays_open(self):
        self.assertEqual(self.answers(), {'first': '', 'second': '', 'third': ''}, 'CONTROL: all three start open')
        one = self.send('first', inReplyTo=self.request)
        two = self.send('second', inReplyTo=f'{self.request}-second')
        self.assertEqual(self.answers(), {'first': one['messageId'], 'second': two['messageId'], 'third': ''})
        states = {c['targetAgentId']: c['state'] for c in self.client.get('/api/v1/contracts?category=channel&includeClosed=true').json()['contracts'] if c['requireReply']}
        self.assertEqual([states['first'], states['second']], ['answered', 'answered'])
        self.assertNotEqual(states['third'], 'answered')

    def test_another_members_copy_names_the_request_but_closes_only_the_repliers_part(self):
        reply = self.send('first', inReplyTo=f'{self.request}-second')
        self.assertEqual(self.answers(), {'first': reply['messageId'], 'second': '', 'third': ''})

    def test_every_stored_copy_of_the_reply_names_the_request(self):
        reply = self.send('first', inReplyTo=f'{self.request}-first')
        for member in ('owner', 'second'):
            inbox = self.client.get(f'/api/v1/messages/inbox/{member}?peek=true').json()['messages']
            self.assertEqual([m['inReplyTo'] for m in inbox if m['id'] == f"{reply['messageId']}-{member}"], [self.request], member)

    def test_a_member_the_reply_wakes_is_told_what_it_answers(self):
        def told(post):
            run = next(r['runId'] for r in post['dispatchRuns'] if r['targetAgentId'] == 'second')
            return self.client.get(f'/api/v1/dispatch/runs/{run}').json()['run']['inReplyTo'] or ''
        self.assertEqual(told(self.send('third')), '', 'CONTROL: an ordinary post')
        self.assertEqual(told(self.send('first', inReplyTo=self.request)), self.request)

    def test_the_request_is_read_once_it_is_answered(self):
        self.assertIn(f'{self.request}-first', self.unread('first'), 'CONTROL')
        self.send('first', inReplyTo=self.request)
        self.assertNotIn(f'{self.request}-first', self.unread('first'))

    def test_a_reply_without_the_link_behaves_as_before(self):
        reply = self.send('first')
        self.assertEqual(self.answers(), {'first': '', 'second': '', 'third': ''})
        self.assertNotIn('warnings', reply)

    def test_an_acknowledgement_leaves_the_part_open(self):
        self.assertIn(f'{self.request}-first', self.unread('first'), 'CONTROL')
        self.send('first', inReplyTo=self.request, type='info', body='Looking at it')
        self.assertEqual(self.answers()['first'], '')
        self.assertNotIn(f'{self.request}-first', self.unread('first'), 'whoever answers a post has read it')

    def test_an_id_from_elsewhere_is_said_and_closes_nothing(self):
        elsewhere = self.send('second', channel='other', type='request', body='Something else')['messageId']
        direct = self.post('messages/send', from_agent='owner', to='first', type='request', subject='s', body='b')['messageId']
        for foreign in ('no-such-message', elsewhere, direct):
            reply = self.send('first', inReplyTo=foreign, body=f'About {foreign}')
            self.assertTrue(any(foreign in w and '#review' in w for w in reply['warnings']), reply.get('warnings'))
        self.assertEqual(self.answers(), {'first': '', 'second': '', 'third': ''})
        self.assertEqual(self.answers(elsewhere), {'first': '', 'third': ''}, 'a reply on one channel closed a request on another')

    def test_taking_the_reply_back_opens_the_part_again(self):
        reply = self.send('first', inReplyTo=self.request)
        self.assertEqual(self.answers()['first'], reply['messageId'], 'CONTROL')
        gone = self.client.delete(f"/api/v1/messages/{reply['messageId']}?requestedBy=first")
        self.assertEqual(gone.status_code, 200, gone.text)
        self.assertEqual(self.answers()['first'], '')
